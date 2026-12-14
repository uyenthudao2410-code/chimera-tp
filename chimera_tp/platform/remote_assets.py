"""Keep a bounded wire representation of the large, rarely changing remote page.

The source of truth is the existing renderer. A private module instance lets
us release its Unicode template after rendering without touching sys.modules
or a renderer already being used by a desktop client.
"""
from __future__ import annotations

import gzip
import importlib.util
import json
import threading
from functools import lru_cache

_RENDERER = __package__ + ".remote_mobile_ui"
_LOCK = threading.Lock()


def _render(name: str, **options) -> bytes:
    spec = importlib.util.find_spec(_RENDERER)
    if spec is None or spec.loader is None:
        raise ImportError(_RENDERER)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        return getattr(module, name)(**options)
    finally:
        # Break private function-to-globals cycles at the end of this request.
        # In particular the HTML f-string would otherwise outlive the result.
        module.__dict__.clear()


@lru_cache(maxsize=1)
def _page(key: str) -> bytes:
    raw = _render("render_remote_html", **json.loads(key))
    return gzip.compress(raw, compresslevel=5, mtime=0)


def remote_page(*, compressed: bool, **options) -> bytes:
    """Preserve supplied peer order, configuration and every escaped byte."""
    key = json.dumps(options, ensure_ascii=False, separators=(",", ":"))
    # A single entry per daemon. Never retain an unusually large inventory.
    with _LOCK:
        encoded = _page(key) if len(key) <= 16384 else _page.__wrapped__(key)
    return encoded if compressed else gzip.decompress(encoded)


@lru_cache(maxsize=1)
def render_manifest_json() -> bytes:
    return _render("render_manifest_json")


@lru_cache(maxsize=1)
def render_icon_svg() -> bytes:
    return _render("render_icon_svg")


@lru_cache(maxsize=1)
def render_apple_touch_icon_png() -> bytes:
    return _render("render_apple_touch_icon_png", size=180)
