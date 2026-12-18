"""Acceptance probe tests on an ephemeral loopback server with only synthetic pixels."""
from __future__ import annotations

from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import queue
import threading

import pytest

from benchmarks.check_live_display import check, live_url, permitted_request


@pytest.mark.parametrize("base,peer", [
    ("http://example.invalid", "fixture"), ("file:///remote", "fixture"),
    ("http://127.0.0.1:7890/foo", "fixture"), ("https://user@example.invalid", "fixture"),
    ("https://example.invalid?foo=bar", "fixture"), ("http://localhost", "a&view=control"),
    ("http://[::1]:12345", "peer/path"),
])
def test_only_explicit_display_origins(base, peer):
    with pytest.raises(ValueError):
        live_url(base, peer)


def test_installed_probe_rejects_mutations_and_downloads():
    base = "https://fixture.invalid:9781"
    route = base + "/v1/topology/remote-power"
    assert live_url(base, "target") == base + "/remote?tab=live&peer=target&view=only"
    assert permitted_request(base, "GET", base + "/remote?tab=live&view=only", None)
    assert permitted_request(base, "POST", route, '{"action":"status","target_peer":"test"}')
    for body in ('{"action":"restart"}', '{"target_peer":[],"action":"status"}',
                 '{"action":"status","operation":"paste"}', '["status"]', '{', None):
        assert not permitted_request(base, "POST", route, body)
    for url in (base + "/remote/input", base + "/remote/fs/download?path=/",
                base + "/v1/topology/remote-control", "https://other.invalid/remote"):
        for method in ("GET", "POST"):
            assert not permitted_request(base, method, url, '{"action":"status"}')


@pytest.mark.parametrize("webkit,mobile", [(False, False), (False, True), (True, True)])
def test_installed_probe_default_profile_and_input_blocking(webkit, mobile):
    playwright = pytest.importorskip("playwright.sync_api")
    pytest.importorskip("PIL")
    from PIL import Image
    from benchmarks.bench_remote_canvas import WIDTH, HEIGHT, tile
    from benchmarks.remote_video_lab import make_handler
    from chimera_tp.platform.remote_mobile_ui import render_remote_html

    sessions, acks = queue.Queue(), queue.Queue()
    html = render_remote_html(default_peer="fixture", peers=["fixture"])
    picture = tile(1, Image.new("RGB", (WIDTH, HEIGHT), (9, 33, 60)), 0)

    def deliver():
        try:
            wire = sessions.get(timeout=25)
            if wire.query.get("codec") == ["tile"]:
                wire.send(bytes((0x56, 1, 1, 0, 0)))
                wire.send(picture[:1] + bytes([7]) + picture[2:])
            else:
                wire.send(bytes((0x56, 1, 0, 0, 0)))
                wire.send(picture)
            acks.put(wire.ack(1, timeout=12))
        except Exception as exc:
            acks.put(exc)

    handler = make_handler(sessions, html)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server, playwright.sync_playwright() as pw:
        server.daemon_threads = True
        base = "http://127.0.0.1:" + str(server.server_port)
        chrome = os.getenv("CHIMERA_LAB_CHROME")
        if not chrome and os.name == "nt":
            installed = Path(os.getenv("PROGRAMFILES", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe"
            if installed.is_file():
                chrome = str(installed)
        browser = pw.webkit.launch(headless=True) if webkit else pw.chromium.launch(
            headless=True, executable_path=chrome,
        )
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        feeder = threading.Thread(target=deliver, daemon=True)
        feeder.start()
        try:
            page = browser.new_page(
                viewport=dict(width=390, height=844) if mobile else dict(width=1366, height=768),
                is_mobile=mobile, has_touch=mobile, service_workers="block",
            )
            result = check(page, base, "fixture", 0.55)
            received = acks.get(timeout=5)
            assert result["ok"], str(result)
            assert not isinstance(received, Exception), received
            assert result["credits"][0]["covered"] == result["wire"]["ack"] == 1
            assert result["stats"]["width"] == WIDTH and result["stats"]["height"] == HEIGHT
            # Deliberately attempt an input command only on the synthetic server.
            rejected = page.evaluate("""() => {
                const before = readOnlyProbe.blocked;
                try { new WebSocket('ws://' + location.host + '/remote/ws?peer=wrong'); }
                catch (_) {}
                WebSocket.prototype.send.call({}, new Uint8Array([3, 0, 4, 5]));
                return readOnlyProbe.blocked - before;
            }""")
            assert rejected == 2
            assert sessions.empty()
        finally:
            browser.close()
            server.shutdown()
            thread.join(2)
            feeder.join(2)


@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_view_lock_cancels_pending_paste_and_respects_saved_choice(engine):
    pytest.importorskip("playwright.sync_api")
    from benchmarks.remote_video_lab import browser_viewer
    from chimera_tp.platform.remote_mobile_ui import render_remote_html

    # Give this fixture access to the actual handlers. The fake clipboard
    # and HTTP responses below never touch the OS or another machine.
    html = render_remote_html(default_peer="fixture", peers=["fixture"], hub_name="fixture")
    anchor = b"  installTouchProfile();"
    assert html.count(anchor) == 1
    html = html.replace(anchor, anchor + b"""
      window.lockLab = {
        lock: setViewOnly, enable: setClipSyncEnabled, send: pushClipToRemote,
        receive: handleClipWsMessage, paste: syncLocalThenPaste,
        pending: () => clipPendingAcks.size, busy: () => pasteSyncBusy,
      };
    """)
    init = """
      window.writes = [];
      window.sentClip = [];
      window.reads = 0;
      window.httpWrites = 0;
      window.inputs = 0;
      Object.defineProperty(navigator, 'clipboard', {value: {
        readText() {
          reads++;
          return new Promise(resolve => { window.finishRead = resolve; });
        },
        writeText(txt) { writes.push(txt); return Promise.resolve(); }
      }});
      const original = WebSocket.prototype.send;
      WebSocket.prototype.send = function(data) {
        const raw = new Uint8Array(data);
        if (raw[0] === 0x17) sentClip.push(JSON.parse(new TextDecoder().decode(raw.slice(1))));
        if ([1,2,3,4,5,16].includes(raw[0])) inputs++;
        return original.call(this, data);
      };
      const request = window.fetch;
      window.fetch = function(url, options) {
        if (String(url).includes('/remote/input') ||
            (String(url).includes('remote-control') && JSON.parse(options.body).op !== 'smart_context'))
          httpWrites++;
        return request.call(this, url, options);
      };
    """
    with browser_viewer(html=html, init=init, engine=engine, mobile=True) as (page, _, _, errors):
        page.wait_for_function("() => window.lockLab !== undefined")
        result = page.evaluate("""async () => {
          const {lock, enable, send, receive, paste, pending, busy} = lockLab;
          const controls = ['btnClipQuick', 'btnClipSyncToggle', 'btnPopClipSync']
            .map(id => document.getElementById(id));
          enable(true);
          const delivery = send({kind:'text', text:'test'}, 2500);
          const begin = pending();
          const read = paste();
          const wasBusy = busy();
          lock(true);
          const notify = new TextEncoder().encode(JSON.stringify({type:'clip', kind:'text', text:'late'}));
          const data = new Uint8Array(notify.length+1);
          data[0] = 0x17;
          data.set(notify,1);
          receive(data.buffer);
          enable(false);
          const disabled = controls.every(el => el.disabled && !el.classList.contains('on'));
          const saved = localStorage.getItem('ch_tv_clipsync');
          await paste();
          lock(false);
          const restored = controls.every(el => !el.disabled && el.classList.contains('on'));
          finishRead('stale');
          await read;
          await Promise.resolve();
          const blockedFallback = (await delivery).stale === true;
          const enabled = sentClip.filter(msg => msg.type === 'enable').map(msg => msg.enabled);
          const sent = sentClip.filter(msg => msg.type === 'set').map(msg => msg.text);
          enable(false);
          lock(true);
          lock(false);
          const off = controls.every(el => !el.disabled && !el.classList.contains('on'));
          return {begin, wasBusy, busy:busy(), pending:pending(), blockedFallback, disabled,
                  saved, restored, off, enabled, sent, reads, writes, inputs, httpWrites};
        }""")
        assert result["begin"] == 1 and result["wasBusy"] and not result["busy"]
        assert result["pending"] == 0 and result["blockedFallback"]
        assert result["disabled"] and result["restored"] and result["off"] and result["saved"] == "1"
        assert result["enabled"][-3:] == [True, False, True]
        assert result["sent"] == ["test"] and result["reads"] == 1 and result["writes"] == []
        assert result["inputs"] == result["httpWrites"] == 0
        assert not errors

