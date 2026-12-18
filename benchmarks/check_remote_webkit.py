"""Check WebKit's native PNG path against the read-only loopback preview.

Requires Playwright WebKit without VideoDecoder. No frames, clipboard contents,
desktop input or screenshots are recorded. Run this check with no other viewers.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

from playwright.sync_api import sync_playwright

from .check_remote_web import Viewer, health
from .display_clients import local_image_blob


class WebKitViewer(Viewer):
    """WebKit reports local image decodes as blob: XHR or image responses."""

    def __init__(self, page, base, mobile):
        self.local_images = 0
        super().__init__(page, base, mobile)

    def network(self, response):
        if (response.status == 200 and response.url == response.request.url
                and local_image_blob(response.request, self.base)
                and response.headers.get("content-type") in ("image/png", "image/jpeg")):
            self.local_images += 1
            return
        super().network(response)


def measure(browser, base, width, height):
    page = browser.new_page(
        viewport={"width": width, "height": height},
        is_mobile=True, has_touch=True, service_workers="block",
    )
    viewer = WebKitViewer(page, base, True)

    def navigate():
        response = page.goto(base + "/")
        assert response.status == 200 and "video=lab" in page.url
        assert "Chỉ xem" in page.title()
        if page.evaluate("typeof VideoDecoder === 'function'"):
            raise RuntimeError("this browser has WebCodecs, use check_remote_web instead")

    def check_tile():
        params = viewer.sockets[-1]
        assert params["codec"] == "tile"
        for key in ("surface", "lossless", "copyrect", "columns", "repeat", "atlas"):
            assert params.get(key) == "1", params
        assert {"switch", "tiles420", "chroma444", "desktop"}.isdisjoint(params)
        stats = viewer.stats()
        assert stats["mode"] == "tile" and stats["codec"] == "PNG 1:1", stats
        assert stats["drawn"] and not stats["errors"] and not stats["dropped"]
        assert stats["lastAck"] is not None and not stats["switchPending"]
        assert not stats["repaintPending"]

    def pause():
        viewer.press("#btnLiveToggle")
        viewer.until(lambda: viewer.stats() is None, 3)
        count = len(viewer.sockets)
        page.wait_for_timeout(1300)
        assert len(viewer.sockets) == count and viewer.stats() is None

    viewer.transition("open", navigate, "tile")
    check_tile()
    layout = [viewer.layout()]
    fullscreen = viewer.fullscreen()
    page.set_viewport_size({"width": height, "height": width})
    viewer.until(lambda: page.evaluate("document.documentElement.clientWidth") == height, 3)
    page.wait_for_timeout(350)
    layout.append(viewer.layout())
    check_tile()
    page.set_viewport_size({"width": width, "height": height})
    viewer.until(lambda: page.evaluate("document.documentElement.clientWidth") == width, 3)
    page.wait_for_timeout(350)
    layout.append(viewer.layout())
    check_tile()
    assert len(viewer.sockets) == 1, "rotation must not restart the stream"

    viewer.transition("reconnect", lambda: page.evaluate("window.testVideoSocket.close()"), "tile")
    check_tile()
    pause()
    viewer.transition("resume", lambda: viewer.press("#btnLiveToggle"), "tile")
    check_tile()
    pause()
    page.close()
    assert not viewer.errors, viewer.errors
    assert not viewer.mode_requests and not viewer.configs
    assert 0x14 in viewer.tags and viewer.tags <= {0x12, 0x14, 0x15}, viewer.tags
    audits = [item.summary() for item in viewer.audits]
    assert len(audits) == len(viewer.sockets) == 3 and not any(r["errors"] for r in audits), audits
    assert all(r["packets"] and r["covered"] == r["packets"] for r in audits), audits
    return {
        "size": [width, height], "layouts": layout, "fullscreen": fullscreen,
        "steps": viewer.steps, "connections": len(viewer.sockets), "credit_audit": audits,
        "allowed_outbound": sorted(viewer.tags), "browser_errors": viewer.errors,
        "clipboard_disable_only": viewer.disable_notifications, "local_images": viewer.local_images,
    }


def run(port, epoch, width, height):
    if not 1024 <= port <= 65535:
        raise ValueError("use a local preview port")
    base = f"http://127.0.0.1:{port}"
    before = health(base)
    assert before.get("standby") == epoch and epoch and not before["active"], before
    with sync_playwright() as player:
        browser = player.webkit.launch(headless=True)
        try:
            result = measure(browser, base, width, height)
            result.update(engine="webkit", version=browser.version, video_decoder=False)
        finally:
            browser.close()
    deadline = time.monotonic() + 4
    after = health(base)
    while after["active"] and time.monotonic() < deadline:
        time.sleep(.1)
        after = health(base)
    assert before["pid"] == after["pid"] and not after["active"]
    delta = {key: after.get(key, 0) - before.get(key, 0)
             for key in ("sessions", "mode_status", "video", "video_written", "video_unsent",
                         "blocked", "ack", "mode_updates", "profile_updates", "closed_transport")}
    assert delta["sessions"] == delta["mode_status"] == result["connections"], delta
    assert delta["ack"] == sum(a["acks"] for a in result["credit_audit"]), delta
    assert delta["video_written"] == sum(a["packets"] for a in result["credit_audit"]), delta
    assert delta["video"] == delta["video_written"] + delta["video_unsent"], delta
    assert not any(delta[k] for k in ("blocked", "mode_updates", "profile_updates", "closed_transport")), delta
    result.update(schema="chimera.preview.webkit.v1", standby=epoch, peer=before["peer"], transport=delta)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--epoch", required=True)
    parser.add_argument("--viewport", choices=("390x844", "844x390"), default="390x844")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    width, height = map(int, args.viewport.split("x"))
    report = run(args.port, args.epoch, width, height)
    with args.out.open("x", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, allow_nan=False)
        f.write("\n")
    print(report["version"], report["size"], report["transport"])


if __name__ == "__main__":
    main()
