"""Playwright probe for the Aether HUD fixture. The guest writes one small JSON receipt."""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
REPORT = "hud-report.json"
INSTRUMENT = """
    window.hudMetrics = {callbacks: 0, contextRequests: 0};
    const schedule = window.requestAnimationFrame.bind(window);
    window.requestAnimationFrame = (fn) => schedule((time) => {
        window.hudMetrics.callbacks++;
        return fn(time);
    });
    const context = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function(kind, ...args) {
        if (kind === 'webgl' || kind === 'webgl2') window.hudMetrics.contextRequests++;
        return context.call(this, kind, ...args);
    };
"""


def observe(browser, html: str, seconds: int) -> dict:
    """Measure both views with the same viewport, mock API and input event on either OS."""
    context = browser.new_context(viewport={"width": 900, "height": 600}, service_workers="block")
    try:
        errors = []
        page = context.new_page()
        page.add_init_script(INSTRUMENT)
        page.on("pageerror", lambda error: errors.append(str(error)))

        def respond(route):
            if not route.request.url.startswith("http://hud.test/"):
                route.abort()
            elif route.request.resource_type == "document":
                route.fulfill(content_type="text/html", body=html)
            else:
                route.fulfill(content_type="application/json", body="{}")

        context.route("**/*", respond)
        page.goto("http://hud.test/", wait_until="domcontentloaded")
        page.wait_for_timeout(seconds * 1000)
        initial = page.evaluate("({...window.hudMetrics})")
        page.keyboard.press("Tab")
        page.wait_for_timeout(1800)
        toggled = page.evaluate("({...window.hudMetrics, tactical: document.body.classList.contains('tac')})")
        return {"browser": browser.version, "window_s": seconds, "initial": initial,
                "after_toggle": toggled, "script_errors": errors}
    finally:
        context.close()


def with_executable(path: str, html: str, seconds: int) -> dict:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as driver:
        with closing(driver.chromium.launch(executable_path=path, headless=True)) as browser:
            return observe(browser, html, seconds)


def with_grid(html: str, seconds: int) -> tuple[dict, dict]:
    from chimera_tp.platform.browser_grid import SharedBrowserGrid
    from playwright.sync_api import sync_playwright

    # This job owns the grid. SnapScope binds its Chromium to the admitted worker's unit.
    with closing(SharedBrowserGrid(cdp_port=0)) as grid:
        session = grid.acquire_session(app="aether-hud", zero_media=False, ttl_s=seconds + 40)
        try:
            with sync_playwright() as driver:
                with closing(driver.chromium.connect_over_cdp(session["cdp_http_url"])) as browser:
                    measurement = observe(browser, html, seconds)
        finally:
            grid.release_session(session["session_id"], shutdown_if_empty=True)
        return measurement, grid.status()


def guest(seconds: int) -> None:
    from importlib.metadata import version

    sys.path.insert(0, str(ROOT))
    if Path.cwd().resolve() != ROOT:
        raise ValueError("The HUD guest requires its private workspace as the working directory")
    raw = (ROOT / "hud.html").read_bytes()
    measurement, state = with_grid(raw.decode("utf-8"), seconds)
    if state["running"] or state["active_sessions"]:
        raise RuntimeError("The HUD guest did not release its browser")
    result = {
        "measurement": measurement,
        "html_sha256": hashlib.sha256(raw).hexdigest(),
        "playwright": version("playwright"),
        "python": sys.version.split()[0],
        "grid_after": {k: state[k] for k in ("binary", "running", "active_sessions", "launches")},
    }
    (ROOT / REPORT).write_text(json.dumps(result, ensure_ascii=True), encoding="utf-8")


if __name__ == "__main__":
    guest(int(sys.argv[1]))
