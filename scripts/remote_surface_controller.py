"""Measure request-to-validated-JPEG latency on Windows over the live PHANTOM route."""

from __future__ import annotations

import base64
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import hashlib
import io
import json
from pathlib import Path
import secrets
import shlex
import shutil
import subprocess
import tempfile
import time

from PIL import Image

from chimera_tp.platform.build_snapshot import artifact_bytes
from chimera_tp.platform.guarded_build import submit
from chimera_tp.platform.work_admission import peer_ssh_route
from scripts import remote_surface_probe as probe
from scripts.measure_aether_hud import peer_python

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    "scripts/remote_surface_probe.py",
    "chimera_tp/__init__.py",
    "chimera_tp/legacy/__init__.py",
    "chimera_tp/platform/__init__.py",
    "chimera_tp/platform/browser_grid.py",
    "chimera_tp/platform/browser_scope.py",
    "chimera_tp/platform/peer_guard.py",
)


def event(stream, kind):
    raw = stream.readline(probe.MAX_LINE + 1)
    if len(raw) > probe.MAX_LINE or not raw.endswith(b"\n"):
        raise ValueError("incomplete or oversized remote surface event")
    value = json.loads(raw)
    if not isinstance(value, dict) or value.get("type") != kind:
        raise ValueError(f"expected a {kind} event")
    return value


def receive(reader):
    browser = event(reader.stdout, "ready")["browser"]
    frames = []
    for index, color in enumerate(probe.COLORS):
        start = time.perf_counter()
        reader.stdin.write(f"{index}\n".encode("ascii"))
        reader.stdin.flush()
        reply = event(reader.stdout, "frame")
        body = base64.b64decode(reply["jpeg"], validate=True)
        digest = hashlib.sha256(body).hexdigest()
        if (reply["index"] != index or not 0 < len(body) <= probe.MAX_FRAME
                or reply["bytes"] != len(body) or digest != reply["sha256"]):
            raise ValueError("JPEG length, digest or frame number does not match")
        with Image.open(io.BytesIO(body)) as img:
            if img.format != "JPEG" or img.size != (640, 360):
                raise ValueError("remote image format or dimensions do not match")
            pixel = img.convert("RGB").getpixel((320, 180))
            if max(abs(a-b) for a, b in zip(pixel, color)) > 5:
                raise ValueError("remote surface pixel does not match the requested color")
        frames.append({"bytes": len(body), "ms": round((time.perf_counter()-start) * 1000, 2),
                       "sha256": digest, "remote_render_ms": reply["remote_render_ms"]})
    return browser, frames


def check_report(job, nonce, browser, frames):
    if job.get("ssh_route") != "phantom_ssh" or job.get("exit_code") != 0:
        raise ValueError("incorrect placement or guest exit code")
    report = json.loads(artifact_bytes(job["artifacts"][probe.REPORT], 32 * 1024))
    expected = [{"index": i, **{k: row[k] for k in ("bytes", "sha256", "remote_render_ms")}}
                for i, row in enumerate(frames)]
    if (report["run"] != nonce or report["frames"] != expected or report["browser"] != browser
            or report["grid_after"]["running"] is not False or report["grid_after"]["active_sessions"] != 0):
        raise ValueError("surface worker receipt differs from the frames verified on Windows")
    return report["grid_after"]


def measure(peer="svhome"):
    ssh, route = peer_ssh_route(peer)
    if route != "phantom_ssh":
        return 75, {"peer": peer, "state": "deferred", "error": "placement_ssh_route_changed",
                    "available_ssh_route": route}
    nonce = secrets.token_hex(16)
    guest_cmd = shlex.join([peer_python(), "-I", "-B", "scripts/remote_surface_probe.py", nonce])
    reader_cmd = [*ssh, shlex.join(["python3", "-I", "-B", "-S", "-u", "-c", probe.READER, nonce])]
    with tempfile.TemporaryDirectory(prefix="chimera-surface-") as folder:
        workspace = Path(folder)
        for name in FILES:
            src = ROOT / name
            if src.resolve(strict=True) != src:
                raise ValueError(f"linked surface input: {name}")
            target = workspace / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
        with ThreadPoolExecutor(max_workers=2) as executor, tempfile.TemporaryFile() as errors:
            with subprocess.Popen(reader_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as reader:
                job_future = executor.submit(submit, guest_cmd, cwd=workspace, peer=peer,
                                             expected_ssh_route=route, artifacts=[probe.REPORT], timeout_s=55,
                                             admission_policy={"job_memory_mib": 512, "job_disk_mib": 128,
                                                               "runtime_seconds": 70})
                stream = executor.submit(receive, reader)
                stream_error = None
                try:
                    done, _ = wait((job_future, stream), timeout=54, return_when=FIRST_COMPLETED)
                    if not done:
                        raise TimeoutError("surface job startup timed out")
                    if job_future not in done or job_future.result().get("ok"):
                        browser, frames = stream.result(timeout=16)
                except (OSError, ValueError, KeyError, TimeoutError) as exc:
                    stream_error = str(exc)
                finally:
                    if not stream.done() and reader.poll() is None:
                        reader.terminate()
                    reader.stdin.close()
                    try:
                        reader.wait(timeout=6)
                    except subprocess.TimeoutExpired:
                        reader.kill()
                        reader.wait(timeout=3)
            job = job_future.result()
            errors.seek(0)
            reader_error = errors.read(1000).decode(errors="replace").strip()
    keys = ("attempt_id", "state", "ssh_route", "exit_code", "remote_cwd", "snapshot", "runtime_guard", "guard_trip")
    placement = {key: job.get(key) for key in keys}
    if not job.get("ok"):
        retry = job.get("state") in {"deferred", "interrupted", "queued"}
        return (75 if retry else 1), {"peer": peer, "placement": placement, "error": job.get("error"),
                                     "stderr": (job.get("stderr") or "")[-1600:]}
    if stream_error or reader.returncode:
        return 1, {"peer": peer, "placement": placement, "error": stream_error or reader_error}
    placement["grid_after"] = check_report(job, nonce, browser, frames)
    return 0, {"peer": peer, "browser": browser, "codec": "JPEG", "frames": frames,
               "timing": "Windows request to verified decoded JPEG pixel", "placement": placement}
