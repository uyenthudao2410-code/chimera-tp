"""Drive the loopback preview through Chrome. Records no screenshots or desktop data.

Run python -m benchmarks.check_remote_web after starting serve_remote_preview.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import time
from urllib.parse import parse_qs, urlsplit
from urllib.request import ProxyHandler, build_opener

from playwright.sync_api import sync_playwright


def health(base: str) -> dict:
    opener = build_opener(ProxyHandler({}))
    with opener.open(base + "/health", timeout=3) as response:
        status = json.load(response)
    if status.get("mode") != "view-only":
        raise RuntimeError("Not the view-only test server")
    return status


class PresentationAudit:
    """Track cumulative WebSocket credits by sequence, without retaining pixels."""

    def __init__(self):
        self.packets = self.acks = self.covered = self.max_outstanding = 0
        self.last_seq = self.last_ack = None
        self.outstanding = []
        self.errors = []

    def received(self, buf):
        if not isinstance(buf, bytes) or not buf or buf[0] not in (0x48, 0x54):
            return
        if len(buf) <= (25 if buf[0] == 0x48 else 22):
            self.errors.append("truncated video")
            return
        seq = int.from_bytes(buf[2:4], "big")
        if self.last_seq is not None and seq != (self.last_seq + 1) & 0xffff:
            self.errors.append("sequence gap")
        self.last_seq = seq
        self.packets += 1
        self.outstanding.append(seq)
        self.max_outstanding = max(self.max_outstanding, len(self.outstanding))
        if len(self.outstanding) > 2:
            self.errors.append("window exceeded")

    def sent(self, buf):
        if not isinstance(buf, bytes) or not buf or buf[0] != 0x14:
            return
        if len(buf) != 3:
            self.errors.append("malformed credit")
            return
        seq = int.from_bytes(buf[1:], "big")
        if seq not in self.outstanding:
            self.errors.append("unmatched credit")
            return
        count = self.outstanding.index(seq) + 1
        self.acks += 1
        self.covered += count
        self.last_ack = seq
        del self.outstanding[:count]

    def summary(self):
        return {
            "packets": self.packets, "acks": self.acks, "covered": self.covered,
            "cumulative_extra": self.covered - self.acks,
            "outstanding": len(self.outstanding), "max_outstanding": self.max_outstanding,
            "last_seq": self.last_seq, "last_ack": self.last_ack, "errors": self.errors.copy(),
        }


class Viewer:
    def __init__(self, page, base: str, mobile: bool):
        self.page = page
        self.base = base
        self.mobile = mobile
        self.errors = []
        self.sockets = []
        self.audits = []
        self.configs = []
        self.mode_requests = []
        self.steps = []
        self.tags = set()
        self.disable_notifications = 0
        page.set_default_timeout(5000)
        page.on("pageerror", lambda e: self.errors.append(str(e)[:120]))
        page.on("console", lambda m: self.errors.append(m.text[:120]) if m.type == "error" else None)
        page.on("response", self.network)
        page.on("websocket", self.socket)
        # Only in this test context. Allows a real local WS close without
        # interrupting the listener or any other viewer.
        page.add_init_script("""
          window.testVideoCodes = [];
          window.WebSocket = class TrackedSocket extends WebSocket {
            constructor(...args) {
              super(...args);
              if (this.url.includes('/remote/ws?')) {
                window.testVideoSocket = this;
                this.addEventListener('close', e => window.testVideoCodes.push(e.code));
              }
            }
          };
        """)

    def network(self, response):
        if not response.url.startswith(self.base + "/") or response.status >= 400:
            self.errors.append(f"unexpected HTTP {response.status} {urlsplit(response.url).path}")

    def socket(self, ws):
        url = urlsplit(ws.url)
        assert url.netloc == urlsplit(self.base).netloc and url.path == "/remote/ws"
        self.sockets.append({k: v[0] for k, v in parse_qs(url.query).items()})
        audit = PresentationAudit()
        self.audits.append(audit)
        ws.on("framereceived", audit.received)

        def check_outbound(buf):
            audit.sent(buf)
            tag = buf[0] if isinstance(buf, bytes) and buf else -1
            if tag == 0x17:
                # stopLive notifies the local socket that sync is disabled,
                # including sessions which never enabled it. Reject other data.
                if buf != b'\x17{"type":"enable","enabled":false}':
                    self.errors.append("unexpected clipboard packet")
                else:
                    self.disable_notifications += 1
                return
            if tag == 0x18:
                if buf not in (b"\x18\x00", b"\x18\x01"):
                    self.errors.append("invalid video mode request")
                else:
                    self.mode_requests.append(buf[1])
            if tag == 0x11:
                obj = json.loads(buf[1:])
                if obj.get("force_full") is True:
                    self.configs.append((obj["max_width"], obj["bitrate_kbps"], obj["chroma444"]))
            self.tags.add(tag)
        ws.on("framesent", check_outbound)
        ws.on("socketerror", lambda error: self.errors.append(str(error)[:80]))

    def until(self, check, timeout=12):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = check()
            if value:
                return value
            self.page.wait_for_timeout(75)
        codes = self.page.evaluate("window.testVideoCodes.slice(-6)")
        status = health(self.base)
        pressure = {k: v for k, v in status.items() if k.startswith("deferred_")}
        raise AssertionError(
            f"timeout after {len(self.sockets)} sessions, {self.errors[:2]}, "
            f"close={codes}, guard={pressure}, viewer={self.stats()}"
        )

    def stats(self):
        return self.page.evaluate("window.__chimeraWSStats")

    def press(self, selector):
        loc = self.page.locator(selector)
        if self.mobile:
            loc.tap()
        else:
            loc.click()

    def transition(self, name, action, codec: str, profile=None):
        count = len(self.sockets)
        swap = name in ("code", "video")
        prior = self.stats() if profile or swap else None
        configs = len(self.configs)
        modes = len(self.mode_requests)

        def committed():
            stats = self.stats() or {}
            if not stats.get("drawn"):
                return False
            if len(self.sockets) > count:
                return True
            if swap and prior:
                return (self.mode_requests[modes:] == [int(codec == "tile")]
                        and stats.get("mode") == codec and stats.get("switchPending") is False
                        and stats.get("modeChanges") == prior.get("modeChanges", 0) + 1
                        and stats["drawn"] > prior["drawn"] and stats["lastAck"] != prior["lastAck"])
            if not profile or not prior or len(self.configs) <= configs:
                return False
            if (self.configs[-1] != profile or stats["drawn"] <= prior["drawn"]
                    or stats.get("lastAck") == prior.get("lastAck")):
                return False
            # The old canvas stays visible during a switch. An unrelated
            # patch must not finish a transition on the previous profile.
            width, bitrate, chroma = profile
            actual = stats.get("codec")
            if not chroma:
                mobile_base = (self.mobile and bitrate >= 4000
                               and self.sockets[-1].get("tiles420") == "1"
                               and actual == "PNG 1:1" and stats.get("mode") == "h264")
                return (actual == "H.264" or mobile_base) and stats["width"] <= width
            return actual in {"PNG 1:1", "H.264 4:4:4", "H.264 + PNG"} and stats["width"] <= width

        start = time.perf_counter()
        action()
        self.until(committed)
        elapsed = round((time.perf_counter() - start) * 1000, 1)
        self.page.wait_for_timeout(550)
        stats = self.stats()
        params = self.sockets[-1].copy()
        reused = len(self.sockets) == count
        if reused and swap:
            assert params.get("switch") == "1" and committed(), (name, params, stats)
            params["codec"] = stats["mode"]
        elif reused:
            assert profile and self.configs[configs:] == [profile] and committed(), (name, stats)
            params.update(w=str(profile[0]), br=str(profile[1]), chroma444=str(int(profile[2])))
        elif profile:
            assert params["w"] == str(profile[0]) and params["br"] == str(profile[1])
            assert (params.get("chroma444") == "1") == profile[2]
        assert params["codec"] == codec, (name, params)
        assert stats and stats["drawn"] and not stats["errors"], (name, stats)
        canvas = self.page.evaluate("""() => {
          const c = [...document.querySelectorAll('#tvCanvas, #tvGlCanvas')].filter(x => x.offsetWidth > 0);
          return c.map(x => [x.id, x.width, x.height]);
        }""")
        assert len(canvas) == 1 and canvas[0][1:] == [stats["width"], stats["height"]], (canvas, stats)
        desktop = (params.get("desktop") == "1" and params.get("adaptive") == "1"
                   and params.get("chroma444") == "1" and params.get("copyrect") == "1")
        tiles420 = (self.mobile and params.get("tiles420") == "1" and params.get("switch") == "1"
                    and params.get("adaptive") == "1" and params.get("copyrect") == "1"
                    and params.get("chroma444") != "1" and int(params["br"]) >= 4000)
        if codec == "h264" and (desktop or tiles420):
            assert stats["mode"] == "h264" and stats["width"] <= int(params["w"]), stats
            assert stats["codec"].startswith("H.264") or stats["codec"] == "PNG 1:1", stats
        else:
            assert stats["codec"].startswith("H.264" if codec == "h264" else "PNG"), stats
        assert self.page.locator("#btnLiveViewOnly").is_disabled()
        assert self.page.evaluate("localStorage.getItem('ch_tv_clipsync')==='0'")
        row = {
            "step": name, "requested": params["codec"], "actual": stats["codec"],
            "width": stats["width"], "height": stats["height"], "canvas": canvas[0][0],
            "first_draw_observed_ms": elapsed, "drawn": stats["drawn"],
            "attempts": len(self.sockets) - count, "received": stats["received"],
            "same_session": reused, "requested_width": int(params["w"]),
            "last_ack": stats.get("lastAck"), "pending": stats["queue"],
            "dropped": stats["dropped"], "rtt_ms": stats["rttMs"], "errors": stats["errors"],
            "host_level": stats["level"], "bitrate_requested_kbps": int(params["br"]),
        }
        self.steps.append(row)
        print(name, stats["codec"], canvas, elapsed, "ms", flush=True)
        return row

    def open_menu(self):
        gear = "#btnInlineGear" if self.page.locator("#btnInlineGear").is_visible() else "#btnFloatGear"
        self.press(gear)
        self.page.locator("#tvPopover").wait_for(state="visible")
        if not self.page.locator("#tvPopover details").evaluate("el => el.open"):
            self.press("#tvPopover summary")
        self.page.locator("#tvWsMetrics").wait_for(state="visible")
        self.page.wait_for_timeout(200)
        # A native desktop may remain lossless with no H.264 access unit
        # until motion begins. Check the actual negotiated path and live HUD.
        def metrics_match():
            stats = self.stats() or {}
            label = stats.get("codec", "")
            query = self.sockets[-1]
            lossless = (label == "PNG 1:1" and stats.get("mode") == "h264"
                        and (query.get("desktop") == "1" or self.mobile and query.get("tiles420") == "1"))
            if not (lossless or label.startswith("H.264")):
                return False
            text = self.page.locator("#tvWsMetrics").inner_text()
            return "P95" in text and label in text

        self.until(metrics_match, 2)

    def layout(self):
        values = self.page.evaluate("""() => {
          const root = document.documentElement;
          const rect = id => document.getElementById(id).getBoundingClientRect();
          const st = rect('tvStage');
          const bar = [...document.querySelectorAll('.tv-inline-bar button')]
            .filter(b => b.offsetWidth > 0).map(b => b.getBoundingClientRect());
          const inside = bar.every(b => b.left >= 0 && b.right <= root.clientWidth + 1);
          return {width: root.clientWidth, height: root.clientHeight, scroll: root.scrollWidth,
                  inside, right: Math.round(st.right), bottom: Math.round(st.bottom)};
        }""")
        assert values["width"] >= values["scroll"] and values["inside"], values
        assert values["bottom"] <= values["height"] + 1, values
        return values

    def fullscreen(self):
        self.press("#btnLiveFull")
        self.until(lambda: self.page.evaluate("document.body.classList.contains('live-full')"), 3)
        self.page.wait_for_timeout(380)
        size = self.page.locator("#tvStage").bounding_box()
        assert abs(size["width"] - self.page.viewport_size["width"]) < 3, size
        assert abs(size["height"] - self.page.viewport_size["height"]) < 3, size
        self.press("#btnFloatFull")
        self.until(lambda: self.page.evaluate("!document.body.classList.contains('live-full')"), 3)
        self.page.wait_for_timeout(250)
        return size

    def run(self, *, touch_profiles=False):
        def navigate():
            doc = self.page.goto(self.base + "/")
            assert doc.status == 200 and "video=lab" in self.page.url
            assert "Chỉ xem" in self.page.title()

        self.transition("open", navigate, "h264")
        geometry = self.layout()
        self.open_menu()
        self.press("#btnPopClose")
        self.page.locator("#tvPopover").wait_for(state="hidden")
        full = self.fullscreen()
        self.transition("code", lambda: self.press("#btnCodeLossless"), "tile")
        self.layout()
        self.transition("video", lambda: self.press("#btnCodeLossless"), "h264")
        if not self.mobile or touch_profiles:
            auto = (1920, 5500, False) if self.mobile else (1920, 12000, True)
            original_width = self.steps[-1]["width"]
            reduced = self.transition("eco", lambda: self.press("#btnAutoPilot"), "h264", (1280, 3200, False))
            restored = self.transition("auto", lambda: self.press("#btnAutoPilot"), "h264", auto)
            if self.mobile and original_width > 1280:
                assert reduced["width"] < original_width and restored["width"] == original_width
            assert self.sockets[-1].get("adaptive") == "1"
            self.open_menu()
            self.transition("manual", lambda: self.page.select_option("#tvPopQuality", "1280:60:3200"),
                            "h264", (1280, 3200, not self.mobile))
            self.press("#btnPopClose")
        self.transition("reconnect", lambda: self.page.evaluate("window.testVideoSocket.close()"), "h264")
        self.press("#btnLiveToggle")
        self.until(lambda: self.stats() is None, 3)
        stopped = len(self.sockets)
        self.page.wait_for_timeout(1350)
        assert len(self.sockets) == stopped and self.stats() is None
        self.transition("resume", lambda: self.press("#btnLiveToggle"), "h264")
        self.press("#btnLiveToggle")
        self.until(lambda: self.stats() is None, 3)
        assert not self.errors, self.errors
        assert 0x14 in self.tags and self.tags <= {0x11, 0x12, 0x14, 0x15, 0x18}, self.tags
        assert self.mode_requests in ([], [1, 0]), self.mode_requests
        return {
            "mobile_emulation": self.mobile, "layout": geometry, "fullscreen": full, "steps": self.steps,
            "client_packet_types": sorted(self.tags), "clipboard_disable_only": self.disable_notifications,
            "browser_errors": self.errors, "connections": len(self.sockets),
            "mode_requests": self.mode_requests,
            "close_codes": self.page.evaluate("window.testVideoCodes.slice()"),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=19780)
    parser.add_argument("--viewport", default="1440x900")
    parser.add_argument("--mobile", action="store_true")
    parser.add_argument("--require-in-place", action="store_true",
                        help="require all three profile changes on one pinned socket, including touch previews")
    parser.add_argument("--require-code-swap", action="store_true",
                        help="require Code and back to video on one capture, including touch previews")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.port}"
    before = health(base)
    if args.require_in_place and not before.get("standby"):
        parser.error("--require-in-place needs a pinned standby")
    width, height = map(int, args.viewport.split("x"))
    chrome = os.getenv("CHIMERA_LAB_CHROME")
    if not chrome and os.name == "nt":
        install = Path(os.getenv("PROGRAMFILES", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe"
        if install.is_file():
            chrome = str(install)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, headless=True)
        try:
            page = browser.new_page(
                viewport={"width": width, "height": height}, is_mobile=args.mobile,
                has_touch=args.mobile, service_workers="block",
            )
            viewer = Viewer(page, base, args.mobile)
            result = viewer.run(touch_profiles=args.require_in_place)
            result.update(browser=browser.version, peer=before["peer"], standby=before.get("standby"))
        finally:
            browser.close()
    # Inspect events delivered by Playwright through context shutdown.
    # The server may already have fetched a packet as the viewer closes.
    # Compare those counters explicitly instead of assuming one ACK per packet.
    result["credit_audit"] = [audit.summary() for audit in viewer.audits]
    after = health(base)
    deadline = time.monotonic() + 2
    while after["active"] > before["active"] and time.monotonic() < deadline:
        time.sleep(.05)
        after = health(base)
    result["acks_delta"] = after["ack"] - before["ack"]
    result["transport_delta"] = {
        key: value - before.get(key, 0)
        for key, value in after.items()
        if key.startswith(("deferred_", "video_")) or key in ("video", "ack", "sessions", "blocked", "closed_transport",
                                                 "profile_updates", "mode_updates", "mode_status", "renegotiate")
    }
    assert result["transport_delta"]["blocked"] == 0 and result["acks_delta"] > 0
    assert sum(s["attempts"] for s in result["steps"]) == result["connections"]
    audit = result["credit_audit"]
    result["relay_minus_received"] = result["transport_delta"]["video"] - sum(a["packets"] for a in audit)
    result["sent_minus_relay_acks"] = sum(a["acks"] for a in audit) - result["acks_delta"]
    delta = result["transport_delta"]
    if "video_written" in delta:
        result["written_minus_received"] = delta["video_written"] - sum(a["packets"] for a in audit)
        assert delta["video"] == delta["video_written"] + delta["video_unsent"], delta
    if args.require_code_swap or args.require_in_place:
        assert len(audit) == result["connections"] and not any(a["errors"] for a in audit), audit
        assert all(a["covered"] + a["outstanding"] == a["packets"] for a in audit), audit
    kept = [step["step"] for step in result["steps"] if step["same_session"]]
    if args.require_code_swap:
        assert kept[:2] == ["code", "video"] and result["mode_requests"] == [1, 0]
        assert result["transport_delta"].get("mode_updates") == 2
        assert result["transport_delta"].get("mode_status") == result["connections"] + 2
    if args.require_in_place:
        assert [step for step in kept if step not in ("code", "video")] == ["eco", "auto", "manual"]
        assert result["transport_delta"].get("profile_updates") == 3
        assert not result["transport_delta"].get("renegotiate")
    result["source"] = base
    if args.json:
        with args.json.open("x", encoding="utf-8") as fp:
            json.dump(result, fp, ensure_ascii=False, indent=2)
    print("OK", result["connections"], result["layout"], result["client_packet_types"])


if __name__ == "__main__":
    main()
