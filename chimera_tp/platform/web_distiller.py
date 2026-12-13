"""CHIMERA SSRF-Safe Singleflight Web-Distiller (Breakthrough #5).

Fetches public web documentation/APIs, collapses concurrent duplicate requests via Singleflight,
caches raw responses in a bounded 4 MiB / 120s LRU, converts HTML -> clean structured Markdown,
and returns ONLY `<= 4 KB` distilled digest or BM25/breadcrumb matches — keeping raw multi-100KB
HTML pages completely out of LLM context.

Hard Security Invariants (SSRF Defense-in-Depth):
  - Strictly `http://` and `https://` schemes only (no `file://`, `gopher://`, `ftp://`, `data:`).
  - Blocks private/local hostnames (`localhost`, `*.local`, `*.internal`, `metadata*`, etc.).
  - Resolves ALL A/AAAA DNS records and blocks loopback, RFC1918, IMDS (`169.254.0.0/16`),
    CGNAT/Tailscale (`100.64.0.0/10`), IPv6 ULA (`fc00::/7`), link-local (`fe80::/10`),
    v4-mapped (`::ffff:0:0/96`), NAT64 (`64:ff9b::/96`), Teredo (`2001::/32`), 6to4 (`2002::/16`).
  - Re-validates EVERY HTTP redirect hop (max 4 hops).
  - Caps download body at 2 MiB and output budget at 4,096 bytes.
"""

from __future__ import annotations

import collections
import hashlib
import html as _html
import ipaddress
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from .smart_digest import (
    extract_find_with_breadcrumbs,
    query_bm25_cached,
    smart_digest,
    truncate_utf8_fence_safe,
)

_MAX_FETCH_BYTES = 2 * 1024 * 1024
_MAX_OUTPUT_BYTES = 4096
_DEFAULT_OUTPUT_BYTES = 3600
_CACHE_TTL_S = 120.0
_CACHE_MAX_ENTRIES = 24
_CACHE_MAX_BYTES = 4 * 1024 * 1024
_MAX_REDIRECTS = 4

_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")
_BENCHMARK_NET = ipaddress.IPv4Network("198.18.0.0/15")
_NAT64_NET = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL_NET = ipaddress.IPv6Network("64:ff9b:1::/48")
_TEREDO_NET = ipaddress.IPv6Network("2001::/32")
_SIXTOFOUR_NET = ipaddress.IPv6Network("2002::/16")
_DOC_V6_NET = ipaddress.IPv6Network("2001:db8::/32")

_BLOCKED_HOSTS = frozenset({
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "instance-data",
})
_BLOCKED_SUFFIXES = (".local", ".internal", ".localhost", ".localdomain", ".home.arpa", ".lan")

_STRIP_BLOCKS_RE = re.compile(
    r"<(script|style|noscript|svg|canvas|iframe|nav|footer|aside|header|form)[^>]*>[\s\S]*?</\1>",
    re.IGNORECASE,
)
_HEADING_RE = re.compile(r"<h([1-6])[^>]*>([\s\S]*?)</h\1>", re.IGNORECASE)
_PRE_RE = re.compile(r"<pre[^>]*>([\s\S]*?)</pre>", re.IGNORECASE)
_LI_RE = re.compile(r"<li[^>]*>([\s\S]*?)</li>", re.IGNORECASE)
_P_BR_RE = re.compile(r"</?(?:p|div|section|article|tr|br|hr)[^>]*>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_TITLE_RE = re.compile(r"<title[^>]*>([\s\S]*?)</title>", re.IGNORECASE)

_LOCK = threading.Lock()
_CACHE: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
_CACHE_BYTES = 0
_INFLIGHT: dict[str, dict[str, Any]] = {}
_STATS = {
    "requests": 0,
    "fetches": 0,
    "cache_hits": 0,
    "singleflight_joins": 0,
    "ssrf_blocked": 0,
    "errors": 0,
    "bytes_before": 0,
    "bytes_after": 0,
}


def get_web_distiller_stats() -> dict[str, Any]:
    with _LOCK:
        st = dict(_STATS)
        st["cache_entries"] = len(_CACHE)
        st["cache_bytes"] = _CACHE_BYTES
    st["bytes_saved"] = max(0, st["bytes_before"] - st["bytes_after"])
    return st


def is_blocked_ip(raw_ip: str) -> tuple[bool, str]:
    """Return `(blocked, reason)` for any IPv4/IPv6 address, unwrapping mapped/NAT64/6to4/Teredo."""
    try:
        ip = ipaddress.ip_address(raw_ip.split("%", 1)[0])
    except ValueError:
        return True, "invalid_ip"

    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            blk, rsn = is_blocked_ip(str(ip.ipv4_mapped))
            return (True, f"v4_mapped_{rsn}") if blk else (False, "ok")
        if ip in _NAT64_NET or ip in _NAT64_LOCAL_NET:
            # Extract embedded IPv4 from low 32 bits
            v4 = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
            blk, rsn = is_blocked_ip(str(v4))
            return (True, f"nat64_{rsn}") if blk else (True, "nat64_blocked")
        if ip in _TEREDO_NET:
            return True, "teredo_blocked"
        if ip in _SIXTOFOUR_NET:
            v4 = ip.sixtofour
            if v4 is not None:
                blk, rsn = is_blocked_ip(str(v4))
                return (True, f"6to4_{rsn}") if blk else (False, "ok")
            return True, "6to4_blocked"
        if ip in _DOC_V6_NET:
            return True, "ipv6_documentation"
        if ip.is_loopback:
            return True, "ipv6_loopback"
        if ip.is_private:
            return True, "ipv6_private_ula"
        if ip.is_link_local:
            return True, "ipv6_link_local"
        if ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            return True, "ipv6_non_global"
        return False, "ok"

    # IPv4 checks
    if ip.is_loopback:
        return True, "ipv4_loopback"
    if ip.is_private:
        return True, "ipv4_rfc1918"
    if ip.is_link_local:
        return True, "ipv4_link_local_imds"
    if ip in _CGNAT_NET:
        return True, "ipv4_cgnat_tailscale"
    if ip in _BENCHMARK_NET:
        return True, "ipv4_benchmark"
    if ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return True, "ipv4_non_global"
    return False, "ok"


def validate_public_url(
    url: str,
    *,
    resolver: Callable[[str, int], list[str]] | None = None,
) -> dict[str, Any]:
    """Validate URL scheme, hostname, and ALL resolved IPv4/IPv6 addresses against SSRF."""
    raw = str(url or "").strip()
    if not raw or len(raw) > 2048:
        return {"ok": False, "error": "ssrf_invalid_url"}
    parsed = urllib.parse.urlsplit(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return {"ok": False, "error": f"ssrf_blocked_scheme:{scheme or 'empty'}"}
    if parsed.username or parsed.password:
        return {"ok": False, "error": "ssrf_userinfo_disallowed"}
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return {"ok": False, "error": "ssrf_missing_host"}
    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError:
        return {"ok": False, "error": "ssrf_invalid_port"}
    if not (1 <= port <= 65535):
        return {"ok": False, "error": "ssrf_invalid_port"}

    if host in _BLOCKED_HOSTS or any(host.endswith(sfx) for sfx in _BLOCKED_SUFFIXES):
        return {"ok": False, "error": f"ssrf_blocked_hostname:{host}"}

    # Literal IP address check first
    try:
        ipaddress.ip_address(host.strip("[]"))
        ips = [host.strip("[]")]
    except ValueError:
        if resolver is not None:
            ips = list(resolver(host, port))
        else:
            try:
                infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
                ips = list(dict.fromkeys(str(info[4][0]) for info in infos if info and info[4]))
            except OSError as exc:
                return {"ok": False, "error": f"dns_resolution_failed:{exc}"}

    if not ips:
        return {"ok": False, "error": "dns_empty_result"}

    for ip_s in ips:
        blocked, reason = is_blocked_ip(ip_s)
        if blocked:
            return {"ok": False, "error": f"ssrf_blocked_ip:{reason}:{ip_s}"}

    return {"ok": True, "url": raw, "host": host, "port": port, "ips": ips}


def html_to_clean_markdown(raw_html: str) -> str:
    """Pure-stdlib HTML -> readable Markdown converter stripping boilerplate chrome."""
    if not raw_html:
        return ""
    title_m = _TITLE_RE.search(raw_html)
    title = _html.unescape(_TAG_RE.sub("", title_m.group(1))).strip() if title_m else ""
    cleaned = _STRIP_BLOCKS_RE.sub("\n", raw_html)

    def _repl_pre(m: re.Match[str]) -> str:
        inner = _html.unescape(_TAG_RE.sub("", m.group(1))).strip("\n")
        return f"\n```\n{inner}\n```\n"

    def _repl_heading(m: re.Match[str]) -> str:
        lvl = int(m.group(1))
        txt = re.sub(r"\s+", " ", _html.unescape(_TAG_RE.sub(" ", m.group(2)))).strip()
        return f"\n{'#' * lvl} {txt}\n" if txt else "\n"

    def _repl_li(m: re.Match[str]) -> str:
        txt = re.sub(r"\s+", " ", _html.unescape(_TAG_RE.sub(" ", m.group(1)))).strip()
        return f"\n- {txt}" if txt else ""

    cleaned = _PRE_RE.sub(_repl_pre, cleaned)
    cleaned = _HEADING_RE.sub(_repl_heading, cleaned)
    cleaned = _LI_RE.sub(_repl_li, cleaned)
    cleaned = _P_BR_RE.sub("\n", cleaned)
    cleaned = _TAG_RE.sub(" ", cleaned)
    cleaned = _html.unescape(cleaned)

    lines: list[str] = []
    if title:
        lines.append(f"# {title}")
    in_code = False
    for raw_ln in cleaned.splitlines():
        s = raw_ln.strip()
        if s.startswith("```"):
            in_code = not in_code
            lines.append("```")
            continue
        if in_code:
            lines.append(raw_ln.rstrip())
        else:
            collapsed = re.sub(r"\s+", " ", s)
            if collapsed:
                lines.append(collapsed)
    return "\n".join(lines)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, *, resolver: Callable[[str, int], list[str]] | None = None) -> None:
        super().__init__()
        self._resolver = resolver
        self._hops = 0

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        self._hops += 1
        if self._hops > _MAX_REDIRECTS:
            raise urllib.error.URLError("ssrf_too_many_redirects")
        check = validate_public_url(newurl, resolver=self._resolver)
        if not check.get("ok"):
            raise urllib.error.URLError(str(check.get("error") or "ssrf_redirect_blocked"))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_http_fetch(
    url: str,
    *,
    timeout_s: float = 12.0,
    resolver: Callable[[str, int], list[str]] | None = None,
) -> dict[str, Any]:
    opener = urllib.request.build_opener(_SafeRedirectHandler(resolver=resolver))
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Chimera-WebDistiller/1.0 (+local-agent-distiller)",
            "Accept": "text/markdown, text/html, application/json, text/plain;q=0.9",
        },
        method="GET",
    )
    with opener.open(req, timeout=max(2.0, min(25.0, float(timeout_s)))) as resp:
        status = int(getattr(resp, "status", 200) or 200)
        final_url = str(resp.geturl() or url)
        ctype = str(resp.headers.get("Content-Type") or "text/plain").split(";", 1)[0].strip().lower()
        chunks: list[bytes] = []
        total = 0
        truncated_fetch = False
        while True:
            buf = resp.read(32768)
            if not buf:
                break
            if total + len(buf) > _MAX_FETCH_BYTES:
                chunks.append(buf[: max(0, _MAX_FETCH_BYTES - total)])
                truncated_fetch = True
                break
            chunks.append(buf)
            total += len(buf)
        raw_bytes = b"".join(chunks)
    return {
        "ok": True,
        "status": status,
        "final_url": final_url,
        "content_type": ctype,
        "body": raw_bytes.decode("utf-8", errors="replace"),
        "raw_bytes": len(raw_bytes),
        "truncated_fetch": truncated_fetch,
    }


def _cache_get(url_key: str) -> dict[str, Any] | None:
    global _CACHE_BYTES
    now = time.monotonic()
    with _LOCK:
        ent = _CACHE.get(url_key)
        if ent is None:
            return None
        if (now - ent["stored_at"]) > _CACHE_TTL_S:
            _CACHE.pop(url_key, None)
            _CACHE_BYTES = max(0, _CACHE_BYTES - ent["size"])
            return None
        _CACHE.move_to_end(url_key)
        return ent["data"]


def _cache_put(url_key: str, data: dict[str, Any]) -> None:
    global _CACHE_BYTES
    sz = int(data.get("raw_bytes") or len(str(data.get("body") or "")))
    if sz > _CACHE_MAX_BYTES:
        return
    with _LOCK:
        old = _CACHE.pop(url_key, None)
        if old is not None:
            _CACHE_BYTES = max(0, _CACHE_BYTES - old["size"])
        _CACHE[url_key] = {"stored_at": time.monotonic(), "size": sz, "data": data}
        _CACHE.move_to_end(url_key)
        _CACHE_BYTES += sz
        while (len(_CACHE) > _CACHE_MAX_ENTRIES or _CACHE_BYTES > _CACHE_MAX_BYTES) and _CACHE:
            _, ev = _CACHE.popitem(last=False)
            _CACHE_BYTES = max(0, _CACHE_BYTES - ev["size"])


def clear_web_distiller_cache() -> None:
    global _CACHE_BYTES
    with _LOCK:
        _CACHE.clear()
        _CACHE_BYTES = 0


def web_digest(
    url: str,
    *,
    query: str | None = None,
    find: str | None = None,
    max_bytes: int = _DEFAULT_OUTPUT_BYTES,
    timeout_s: float = 12.0,
    bypass_cache: bool = False,
    _fetcher: Callable[[str], dict[str, Any]] | None = None,
    _resolver: Callable[[str, int], list[str]] | None = None,
) -> dict[str, Any]:
    """Fetch a public URL via SSRF-safe Singleflight and return a <=4KB distilled payload."""
    t0 = time.perf_counter()
    with _LOCK:
        _STATS["requests"] += 1

    cap = max(400, min(_MAX_OUTPUT_BYTES, int(max_bytes or _DEFAULT_OUTPUT_BYTES)))

    check = validate_public_url(url, resolver=_resolver)
    if not check.get("ok"):
        with _LOCK:
            _STATS["ssrf_blocked"] += 1
        return {
            "ok": False,
            "ssrf_blocked": True,
            "error": str(check.get("error") or "ssrf_blocked"),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    norm_url = check["url"]
    cache_hit = False
    singleflight_joined = False
    fetched: dict[str, Any] | None = None

    if not bypass_cache:
        cached = _cache_get(norm_url)
        if cached is not None:
            fetched = cached
            cache_hit = True
            with _LOCK:
                _STATS["cache_hits"] += 1

    if fetched is None:
        # Singleflight coalescing across concurrent workers
        flight: dict[str, Any] | None = None
        is_leader = False
        with _LOCK:
            flight = _INFLIGHT.get(norm_url)
            if flight is None:
                flight = {"event": threading.Event(), "result": None, "error": None}
                _INFLIGHT[norm_url] = flight
                is_leader = True
            else:
                singleflight_joined = True
                _STATS["singleflight_joins"] += 1

        if is_leader:
            try:
                with _LOCK:
                    _STATS["fetches"] += 1
                if _fetcher is not None:
                    res = _fetcher(norm_url)
                else:
                    res = _default_http_fetch(norm_url, timeout_s=timeout_s, resolver=_resolver)
                flight["result"] = res
                if isinstance(res, dict) and res.get("ok"):
                    _cache_put(norm_url, res)
            except Exception as exc:
                flight["error"] = str(exc)
            finally:
                flight["event"].set()
                with _LOCK:
                    _INFLIGHT.pop(norm_url, None)
        else:
            flight["event"].wait(timeout=max(5.0, float(timeout_s) + 3.0))

        if flight.get("error"):
            err_s = str(flight["error"])
            is_ssrf = "ssrf_" in err_s
            with _LOCK:
                if is_ssrf:
                    _STATS["ssrf_blocked"] += 1
                else:
                    _STATS["errors"] += 1
            return {
                "ok": False,
                "ssrf_blocked": is_ssrf,
                "error": err_s,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        fetched = flight.get("result")

    if not isinstance(fetched, dict) or not fetched.get("ok"):
        with _LOCK:
            _STATS["errors"] += 1
        return {
            "ok": False,
            "error": str((fetched or {}).get("error") or "fetch_failed"),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    raw_body = str(fetched.get("body") or "")
    ctype = str(fetched.get("content_type") or "text/plain").lower()
    raw_bytes = int(fetched.get("raw_bytes") or len(raw_body.encode("utf-8", errors="replace")))

    if "html" in ctype or raw_body.lstrip()[:64].lower().startswith(("<!doctype html", "<html")):
        normalized_text = html_to_clean_markdown(raw_body)
        hint_kind: str | None = "markdown"
    elif "json" in ctype:
        normalized_text = raw_body
        hint_kind = "json"
    else:
        normalized_text = raw_body
        hint_kind = None

    content_sha = hashlib.sha256(normalized_text.encode("utf-8", errors="replace")).hexdigest()
    mode = "smart_digest"
    digest_kind = hint_kind or "flat"
    index_cache_hit = False
    distilled = ""

    if isinstance(query, str) and query.strip():
        mode = "bm25"
        qres = query_bm25_cached(f"web:{content_sha}", normalized_text, query.strip(), budget_bytes=cap, top_k=5)
        distilled = str(qres.get("text") or "")
        index_cache_hit = bool(qres.get("index_cache_hit", False))
        digest_kind = "bm25"
        if not distilled:
            sd = smart_digest(normalized_text, budget_bytes=cap, hint_kind=hint_kind)
            distilled = str(sd.get("text") or "")
            digest_kind = str(sd.get("kind") or "flat")
    elif isinstance(find, str) and find.strip():
        mode = "find"
        fres = extract_find_with_breadcrumbs(normalized_text, find.strip(), budget_bytes=cap)
        distilled = str(fres.get("text") or "")
        digest_kind = "find"
    else:
        sd = smart_digest(normalized_text, budget_bytes=cap, hint_kind=hint_kind)
        distilled = str(sd.get("text") or "")
        digest_kind = str(sd.get("kind") or "flat")

    out_bytes = len(distilled.encode("utf-8", errors="replace"))
    with _LOCK:
        _STATS["bytes_before"] += raw_bytes
        _STATS["bytes_after"] += out_bytes

    return {
        "ok": True,
        "url": norm_url,
        "final_url": str(fetched.get("final_url") or norm_url),
        "status": int(fetched.get("status") or 200),
        "content_type": ctype,
        "cache_hit": cache_hit,
        "singleflight_joined": singleflight_joined,
        "index_cache_hit": index_cache_hit,
        "mode": mode,
        "digest_kind": digest_kind,
        "bytes_before": raw_bytes,
        "bytes_after": out_bytes,
        "bytes_saved": max(0, raw_bytes - out_bytes),
        "content": distilled,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }
