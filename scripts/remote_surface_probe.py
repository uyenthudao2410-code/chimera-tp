"""Render three synthetic JPEG frames inside one short-lived, guarded Chromium session."""

from __future__ import annotations

import base64
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
COLORS = ((35, 67, 99), (140, 95, 12), (19, 130, 71))
VIEWPORT = {"width": 640, "height": 360}
REPORT = "surface-report.json"
MAX_FRAME = 256 * 1024
MAX_LINE = 384 * 1024


# This peer-side reader only exchanges the three numbered requests and their
# replies. The CDP port and the browser profile stay inside the guarded job.
READER = r"""
import os, pathlib, re, socket, sys, time
nonce = sys.argv[1]
if not re.fullmatch(r"[0-9a-f]{32}", nonce):
    sys.exit("invalid surface run ID")
address = pathlib.Path("/run/user", str(os.getuid()), "snap.chromium/chimera-peer-guest", "surface-" + nonce)
stop = time.monotonic() + 32
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
    while True:
        try:
            channel.connect(str(address))
            break
        except (FileNotFoundError, ConnectionRefusedError):
            if time.monotonic() >= stop:
                sys.exit("surface job did not become ready")
            time.sleep(.1)
    channel.settimeout(15)
    with channel.makefile("rb") as incoming:
        for position in range(4):
            if position:
                request = sys.stdin.buffer.readline(8)
                if request != ("%d\n" % (position - 1)).encode():
                    sys.exit("surface controller closed or sent a different frame number")
                channel.sendall(request)
            message = incoming.readline(393217)
            if not message.endswith(b"\n") or len(message) > 393216:
                sys.exit("invalid surface response")
            sys.stdout.buffer.write(message)
            sys.stdout.buffer.flush()
"""


def socket_name(nonce):
    if not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise ValueError("invalid surface run ID")
    parent = Path("/run/user", str(os.getuid()), "snap.chromium/chimera-peer-guest")
    if os.environ.get("RUNTIME_DIRECTORY") != str(parent):
        raise RuntimeError("surface job requires its private service runtime directory")
    info = parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError("surface runtime directory is not private")
    return parent / ("surface-" + nonce)


def send_event(channel, **fields):
    encoded = json.dumps(fields, separators=(",", ":"), allow_nan=False).encode() + b"\n"
    if len(encoded) > MAX_LINE:
        raise ValueError("surface event exceeds its frame limit")
    channel.sendall(encoded)


def render(channel, browser):
    frames = []
    with closing(browser.new_context(viewport=VIEWPORT)) as context, channel.makefile("rb") as requests:
        page = context.new_page()
        send_event(channel, type="ready", browser=browser.version)
        for index, color in enumerate(COLORS):
            if requests.readline(8) != f"{index}\n".encode("ascii"):
                raise ValueError("missing or out-of-order surface request")
            start = time.perf_counter()
            page.set_content(f'<body style="background:rgb{color}">CHIMERA test</body>')
            frame = page.screenshot(type="jpeg", quality=65)
            render_ms = round((time.perf_counter() - start) * 1000, 2)
            if not 0 < len(frame) <= MAX_FRAME:
                raise ValueError("unexpected size of synthetic JPEG")
            row = {"index": index, "bytes": len(frame), "sha256": hashlib.sha256(frame).hexdigest(),
                   "remote_render_ms": render_ms}
            send_event(channel, type="frame", **row, jpeg=base64.b64encode(frame).decode("ascii"))
            frames.append(row)
    return frames


def guest(nonce):
    from chimera_tp.platform.browser_grid import SharedBrowserGrid
    from playwright.sync_api import sync_playwright

    if Path.cwd().resolve() != ROOT:
        raise ValueError("surface guest must run in its private workspace")
    address = socket_name(nonce)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(address))
        try:
            server.listen(1)
            server.settimeout(18)
            with closing(SharedBrowserGrid(cdp_port=0)) as grid:
                session = grid.acquire_session(app="remote-surface", zero_media=False, ttl_s=60)
                try:
                    with closing(server.accept()[0]) as channel, sync_playwright() as driver:
                        channel.settimeout(12)
                        with closing(driver.chromium.connect_over_cdp(session["cdp_http_url"])) as browser:
                            version = browser.version
                            frames = render(channel, browser)
                finally:
                    grid.release_session(session["session_id"], shutdown_if_empty=True)
                state = grid.status()
        finally:
            address.unlink(missing_ok=True)
    if state["running"] or state["active_sessions"]:
        raise RuntimeError("surface browser did not close")
    report = {"run": nonce, "browser": version, "frames": frames,
              "grid_after": {key: state[key] for key in ("binary", "running", "active_sessions", "launches")}}
    (ROOT / REPORT).write_text(json.dumps(report), encoding="utf-8")


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    guest(sys.argv[1])
