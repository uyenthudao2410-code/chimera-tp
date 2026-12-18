"""Check the installed Live page without submitting desktop input or saving pixels.

Use an ephemeral browser context, one explicit machine, the normal viewer URL
and an independent outbound filter. A real peer must be authorized for viewing.
This is a functional smoke test. Its observers add overhead to timing samples.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import urlencode, urlsplit

from .check_remote_web import PresentationAudit
from .display_clients import local_image_blob


# This guard is private to the test context. Production view-only controls
# remain enabled and must independently suppress all input and clipboard data.
WATCH = r"""
(() => {
  const target = __TARGET__;
  const readOnlyProbe = window.readOnlyProbe = {
    opened: 0, closed: [], blocked: 0, disabled: 0, frames: 0, hints: 0,
    ack: 0, query: null, last: null, paintedAt: null, ping: 0
  };
  const Native = window.WebSocket;
  window.WebSocket = class ReadOnlyVideo extends Native {
    constructor(url, ...rest) {
      const u = new URL(url, location.href);
      const params = u.searchParams;
      if (u.host !== location.host || u.pathname !== '/remote/ws' || u.username || u.password ||
          u.protocol !== (location.protocol === 'https:' ? 'wss:' : 'ws:') ||
          params.getAll('peer').length !== 1 || params.get('peer') !== target ||
          params.get('monitor') !== '1' || params.has('axis')) {
        readOnlyProbe.blocked++;
        throw new Error('Unrequested channel or destination');
      }
      super(url, ...rest);
      readOnlyProbe.opened++;
      const keys = ['codec', 'adaptive', 'copyrect', 'desktop', 'avcinit', 'tiles420',
                    'surface', 'switch', 'columns', 'repeat', 'atlas', 'lossless'];
      readOnlyProbe.query = Object.fromEntries(keys.filter(k => params.has(k))
        .map(k => [k, params.get(k)]));
      this.addEventListener('message', event => {
        if (!(event.data instanceof ArrayBuffer) || !event.data.byteLength) return;
        const tag = new Uint8Array(event.data, 0, 1)[0];
        if (tag === 0x54 || tag === 0x48) readOnlyProbe.frames++;
        if (tag === 0x58) readOnlyProbe.hints++;
      });
      this.addEventListener('close', event => readOnlyProbe.closed.push(event.code));
    }
    send(value) {
      const bytes = value instanceof ArrayBuffer ? new Uint8Array(value)
        : ArrayBuffer.isView(value)
          ? new Uint8Array(value.buffer, value.byteOffset, value.byteLength)
          : new Uint8Array(0);
      const n = bytes.byteLength, tag = bytes[0];
      if (tag === 0x14 && n === 3) {
        readOnlyProbe.ack++;
        readOnlyProbe.last = bytes[1] * 256 + bytes[2];
        if (readOnlyProbe.paintedAt === null) readOnlyProbe.paintedAt = performance.now();
      } else if (tag === 0x12 && n === 9) {
        readOnlyProbe.ping++;
      } else if (tag === 0x17 && n < 96 && new TextDecoder().decode(bytes.subarray(1)) ===
                 '{"type":"enable","enabled":false}') {
        readOnlyProbe.disabled++;
        return;
      } else if (!(tag === 0x15 && n === 1) &&
                 !(tag === 0x18 && n === 2 && bytes[1] < 2)) {
        readOnlyProbe.blocked++;
        return;
      }
      super.send(value);
    }
  };
})();
"""


def live_url(base: str, peer: str) -> str:
    parsed = urlsplit(base)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", peer):
        raise ValueError("choose one configured machine")
    if (parsed.path or parsed.query or parsed.fragment or parsed.username is not None
            or parsed.password is not None or not parsed.hostname or parsed.port == 0):
        raise ValueError("use a base origin without credentials or a route")
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1")
    ):
        raise ValueError("a non-loopback origin requires HTTPS")
    return base + "/remote?" + urlencode(dict(tab="live", peer=peer, view="only"))


def permitted_request(base, method, url, body):
    dest = urlsplit(url)
    source = urlsplit(base)
    if (dest.scheme, dest.netloc) != (source.scheme, source.netloc):
        return False
    if method == "GET":
        return dest.path in {
            "/remote", "/remote/manifest.webmanifest", "/remote/icon.svg",
            "/remote/apple-touch-icon.png", "/favicon.ico",
        }
    if method != "POST" or dest.path != "/v1/topology/remote-power" or dest.query:
        return False
    try:
        obj = json.loads(body or "")
    except (ValueError, TypeError, RecursionError):
        return False
    return (
        isinstance(obj, dict) and obj.get("action") == "status"
        and set(obj) <= {"action", "target_peer"}
        and ("target_peer" not in obj or (isinstance(obj["target_peer"], str)
             and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", obj["target_peer"]) is not None))
    )


def check(page, base, peer, seconds):
    url = live_url(base, peer)
    audits = []
    blocked = []
    errors = []

    def route(req):
        r = req.request
        if local_image_blob(r, base) or permitted_request(base, r.method, r.url, r.post_data):
            return req.continue_()
        blocked.append([r.method, urlsplit(r.url).scheme, r.resource_type])
        req.abort()

    def observe(ws):
        audit = PresentationAudit()
        audits.append(audit)
        ws.on("framereceived", audit.received)
        ws.on("framesent", audit.sent)
        ws.on("socketerror", lambda _: errors.append("socket"))

    page.route("**/*", route)
    page.on("websocket", observe)
    page.on("pageerror", lambda _: errors.append("page"))
    page.add_init_script(WATCH.replace("__TARGET__", json.dumps(peer)))
    response = page.goto(url, wait_until="domcontentloaded", timeout=15000)
    if not response or response.status != 200 or page.url != url:
        raise ValueError("unexpected page or redirect")
    from playwright.sync_api import TimeoutError as BrowserTimeout
    try:
        page.wait_for_function(
            "() => (window.readOnlyProbe.ack > 0 && window.__chimeraWSStats?.drawn > 0) "
            "|| window.readOnlyProbe.blocked > 0 || window.readOnlyProbe.closed.length > 0",
            timeout=22000,
        )
    except BrowserTimeout:
        errors.append("frame timeout")
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        page.wait_for_timeout(200)
    result = page.evaluate("""() => {
      const s = window.__chimeraWSStats || {};
      const keys = ['drawn','received','errors','queue','dropped','width','height','lastAck',
                    'codec','mode','avcInitAttempted','avcInitUsed','decoderFallbacks'];
      return {wire: window.readOnlyProbe,
              only: document.getElementById('btnLiveViewOnly').classList.contains('on'),
              stats: Object.fromEntries(keys.map(k => [k, s[k]]))};
    }""")
    wire, stats = result["wire"], result["stats"]
    result.update(http=response.status, blocked_http=blocked, errors=errors,
                  credits=[a.summary() for a in audits])
    query = wire.get("query") or {}
    # Browser callbacks and the Python observer can sample slightly different
    # points within the two-frame credit window. Verify each view on its own.
    valid = (
        result["only"] and not errors and not blocked and not wire["blocked"]
        and wire["opened"] == 1 and not wire["closed"] and wire["frames"] >= wire["ack"] >= 1
        and query.get("copyrect") == "1" and query.get("atlas") == "1"
        and (stats.get("width") or 0) >= 2 and (stats.get("height") or 0) >= 2
        and stats.get("drawn", 0) >= 1 and stats.get("lastAck") == wire["last"]
        and stats.get("errors") == 0 and stats.get("queue", 99) <= 2
        and wire["hints"] <= 1 and len(audits) == 1 and audits[0].covered >= 1
        and not audits[0].errors
    )
    result["ok"] = bool(valid)
    return result


def main():
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--peer", required=True)
    parser.add_argument("--seconds", type=int, default=6, choices=range(2, 61))
    parser.add_argument("--engine", choices=("chrome", "webkit"), default="chrome")
    parser.add_argument("--mobile", action="store_true")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    live_url(args.base, args.peer)
    if args.out.exists() or not args.out.parent.is_dir():
        parser.error("choose a new report under an existing directory")
    width, height = (390, 844) if args.mobile else (1366, 768)
    result = dict(schema="chimera.live.display.v1", checked=datetime.now(timezone.utc).isoformat(),
                  engine=args.engine, viewport=[width, height], seconds=args.seconds,
                  https=args.base.startswith("https://"), mobile=args.mobile)
    with sync_playwright() as pw:
        if args.engine == "chrome":
            binary = Path(os.getenv("PROGRAMFILES", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe"
            chrome = os.getenv("CHIMERA_LAB_CHROME") or (str(binary) if binary.is_file() else None)
            browser = pw.chromium.launch(executable_path=chrome, headless=True)
        else:
            browser = pw.webkit.launch(headless=True)
        try:
            result["version"] = browser.version
            page = browser.new_page(viewport=dict(width=width, height=height), is_mobile=args.mobile,
                                    has_touch=args.mobile, service_workers="block", permissions=[])
            result.update(check(page, args.base, args.peer, args.seconds))
        finally:
            browser.close()
    with args.out.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    print(json.dumps(result, ensure_ascii=True))
    if not result["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
