"""CHIMERA BEAM (v38) — Cross-OS File Explorer, Zero-RAM Binary Streaming & Direct Peer-to-Peer Transfer.

Lazy-imported on demand so daemon idle RSS stays strictly < 80 MiB (Law 7).
Supports:
  - Cross-OS directory browsing (Windows drives/bookmarks + Linux paths)
  - Zero-RAM 256 KiB chunked HTTP streaming download & upload (up to 4 GiB, SHA-256 verified)
  - Direct machine-to-machine streaming Beam (DaoChienThang <-> win-desktop <-> svhome) with live progress & MB/s
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import platform
import subprocess
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

from . import remote_control as _rc

_CHUNK_SIZE = 256 * 1024  # 256 KiB streaming buffer (fast LAN throughput, <0.5 MiB RAM)
_MAX_STREAM_UPLOAD_BYTES = 4 * 1024 * 1024 * 1024  # 4 GiB
_CONNECT_TIMEOUT_S = 3.5  # Fast-fail TCP connect before elevating socket timeout for multi-GB streaming

_BEAM_LOCK = threading.Lock()
_BEAM_JOBS: dict[str, dict[str, Any]] = {}
_BEAM_ORDER: list[str] = []
_BEAM_HISTORY_MAX = 40


def _fmt_content_disp(filename: str) -> str:
    safe_ascii = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in filename) or "file.bin"
    utf8_q = urllib.parse.quote(filename, safe="")
    return f"attachment; filename=\"{safe_ascii}\"; filename*=UTF-8''{utf8_q}"


def _win_drives() -> list[dict[str, str]]:
    if os.name != "nt":
        return []
    out: list[dict[str, str]] = []
    try:
        import ctypes

        mask = int(ctypes.windll.kernel32.GetLogicalDrives())
        for i in range(26):
            if mask & (1 << i):
                letter = chr(ord("A") + i)
                root = f"{letter}:\\"
                if os.path.exists(root):
                    out.append({"label": f"💾 {letter}:", "path": root})
    except Exception:
        pass
    return out


def fs_roots() -> list[dict[str, str]]:
    """Curated quick-jump roots for Windows or Linux."""
    roots: list[dict[str, str]] = []
    seen: set[str] = set()

    def _add(label: str, p: Path) -> None:
        try:
            if not p.exists() or not p.is_dir():
                return
            s = str(p)
            k = s.lower() if os.name == "nt" else s
            if k in seen:
                return
            seen.add(k)
            roots.append({"label": label, "path": s})
        except Exception:
            pass

    _add("📥 Inbox", _rc._inbox_dir())
    home = Path.home()
    _add("🖥 Desktop", home / "Desktop")
    _add("⬇ Downloads", home / "Downloads")
    _add("📄 Documents", home / "Documents")
    _add("🏠 Home", home)
    if os.name == "nt":
        for drv in _win_drives():
            k = drv["path"].lower()
            if k not in seen:
                seen.add(k)
                roots.append(drv)
    else:
        _add("💽 /mnt", Path("/mnt"))
        _add("📂 /tmp", Path("/tmp"))
    return roots


def fs_list(path: str = "", *, limit: int = 240) -> dict[str, Any]:
    """List directory contents with folders first, quick-jump roots, and clean metadata."""
    raw_p = str(path or "").strip()
    if not raw_p:
        target = _rc._inbox_dir()
    else:
        target = Path(raw_p).expanduser()
    try:
        if not target.exists():
            return {"ok": False, "error": f"path_not_found:{target}", "roots": fs_roots()}
        if not target.is_dir():
            target = target.parent
        resolved = target.resolve()
    except Exception as exc:
        return {"ok": False, "error": f"path_error:{exc}", "roots": fs_roots()}

    cap = max(20, min(500, int(limit or 240)))
    dirs: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    truncated = False
    try:
        with os.scandir(str(resolved)) as it:
            for entry in it:
                name = entry.name
                if name.startswith(".") and name not in (".chimera", ".env"):
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    st = entry.stat(follow_symlinks=False)
                    item = {
                        "name": name,
                        "path": entry.path,
                        "is_dir": is_dir,
                        "bytes": 0 if is_dir else int(st.st_size),
                        "mtime": round(float(st.st_mtime), 1),
                        "ext": "" if is_dir else Path(name).suffix.lower().lstrip(".")[:12],
                    }
                    if is_dir:
                        dirs.append(item)
                    else:
                        files.append(item)
                except OSError:
                    continue
                if len(dirs) + len(files) >= cap + 80:
                    truncated = True
                    break
    except PermissionError:
        return {"ok": False, "error": f"permission_denied:{resolved}", "roots": fs_roots()}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:140], "roots": fs_roots()}

    dirs.sort(key=lambda x: x["name"].lower())
    files.sort(key=lambda x: (-x["mtime"], x["name"].lower()))
    combined = (dirs + files)[:cap]
    if len(dirs) + len(files) > cap:
        truncated = True
    parent_p = str(resolved.parent) if resolved.parent != resolved else ""
    return {
        "ok": True,
        "os": "windows" if os.name == "nt" else platform.system().lower(),
        "path": str(resolved),
        "parent": parent_p,
        "roots": fs_roots(),
        "count": len(combined),
        "truncated": truncated,
        "entries": combined,
    }


def fs_mkdir(parent: str, name: str) -> dict[str, Any]:
    safe = _rc._safe_filename(name)
    base = Path(str(parent or "").strip()).expanduser() if str(parent or "").strip() else _rc._inbox_dir()
    if not base.is_dir():
        return {"ok": False, "error": f"parent_not_dir:{base}"}
    dst = base / safe
    try:
        dst.mkdir(parents=True, exist_ok=True)
        return {"ok": True, "path": str(dst.resolve()), "name": safe}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:140]}


def fs_open(path: str) -> dict[str, Any]:
    fp = Path(str(path or "").strip()).expanduser()
    if not fp.exists():
        return {"ok": False, "error": f"not_found:{fp}"}
    try:
        if os.name == "nt":
            if fp.is_file():
                subprocess.Popen(["explorer.exe", f"/select,{fp}"])
            else:
                os.startfile(str(fp))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(fp if fp.is_dir() else fp.parent)])
        return {"ok": True, "path": str(fp)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:140]}


def _open_peer_http(endpoint: str, timeout: float = 30.0) -> tuple[http.client.HTTPConnection, str]:
    u = urllib.parse.urlparse(str(endpoint).rstrip("/"))
    host = u.hostname or "127.0.0.1"
    port = u.port or (443 if u.scheme == "https" else 80)
    if u.scheme == "https":
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(host, port, timeout=timeout)
    else:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
    return conn, (u.path or "").rstrip("/")


def _connect_peer_http(
    endpoint: str,
    *,
    connect_timeout: float = _CONNECT_TIMEOUT_S,
    io_timeout: float = 30.0,
) -> tuple[http.client.HTTPConnection, str]:
    """Establish TCP/TLS with fast-fail connect timeout, then elevate socket timeout for streaming I/O."""
    conn, prefix = _open_peer_http(endpoint, timeout=connect_timeout)
    try:
        conn.connect()
        conn.timeout = io_timeout
        if conn.sock is not None:
            conn.sock.settimeout(io_timeout)
        return conn, prefix
    except Exception:
        try:
            conn.close()
        except Exception:
            pass
        raise


def _resolve_route(daemon_ref: Any, peer_name: str, pool: Any) -> tuple[list[str], str, bool] | None:
    mm = daemon_ref.platform.mycelium
    if hasattr(pool, "resolve_peer_route"):
        return pool.resolve_peer_route(mm, peer_name)
    r = pool.resolve_peer(mm, peer_name)
    return (r[0], r[1], False) if r else None


def _resolve_hub_fallback(daemon_ref: Any, peer_name: str) -> tuple[list[str], str] | None:
    """Return Hub relay endpoints (e.g. svhome) for 1-hop fallback when direct peer endpoints fail."""
    mm = daemon_ref.platform.mycelium
    st_m = mm.status() if hasattr(mm, "status") else {}
    if not isinstance(st_m, dict) or str(st_m.get("role") or "").lower() == "hub":
        return None
    peers_list = list(st_m.get("peers") or [])
    key = peer_name.lower()
    target_cfg = next((p for p in peers_list if str(p.get("name") or "").lower() == key), None)
    relay_via = str((target_cfg or {}).get("relay_via") or "").strip().lower()
    ordered_hubs: list[dict[str, Any]] = []
    if relay_via:
        for p in peers_list:
            nm = str(p.get("name") or "").lower()
            if nm == relay_via and nm != key:
                ordered_hubs.append(p)
    for p in peers_list:
        nm = str(p.get("name") or "").lower()
        if str(p.get("role") or "").lower() == "hub" and nm != key and p not in ordered_hubs:
            ordered_hubs.append(p)
    hub_eps: list[str] = []
    for hp in ordered_hubs:
        for hep in hp.get("endpoints") or []:
            ep = str(hep or "").strip()
            if ep and ep not in hub_eps:
                hub_eps.append(ep)
    if not hub_eps:
        return None
    sec = (mm.get_peer_secret() or "") if hasattr(mm, "get_peer_secret") else ""
    return hub_eps, sec


def _candidate_routes(
    daemon_ref: Any,
    peer_name: str,
    pool: Any,
    *,
    hop: int = 0,
) -> list[tuple[str, str, bool]] | None:
    """Build ordered (endpoint, secret, via_hub) attempts: direct first, then 1-hop Hub fallback."""
    resolved = _resolve_route(daemon_ref, peer_name, pool)
    if not resolved:
        return None
    eps, sec, via_hub = resolved
    out: list[tuple[str, str, bool]] = []
    seen: set[str] = set()
    for ep in eps:
        e = str(ep or "").strip()
        if e and e not in seen:
            seen.add(e)
            out.append((e, sec, via_hub))
    if not via_hub and hop == 0:
        hub_fb = _resolve_hub_fallback(daemon_ref, peer_name)
        if hub_fb:
            hub_eps, hub_sec = hub_fb
            for hep in hub_eps:
                if hep not in seen:
                    seen.add(hep)
                    out.append((hep, hub_sec or sec, True))
    return out


def _read_hop_count(qs: dict[str, list[str]], handler: Any) -> int:
    q_hop = 0
    h_hop = 0
    try:
        q_hop = int((qs.get("hop") or ["0"])[0] or "0")
    except ValueError:
        q_hop = 0
    try:
        h_hop = int(handler.headers.get("X-Chimera-Relay-Hop") or "0")
    except Exception:
        h_hop = 0
    return max(0, q_hop, h_hop)


def _offline_error_payload(code_prefix: str, peer_name: str, detail: str) -> dict[str, Any]:
    return {
        "ok": False,
        "error": f"{code_prefix}:{detail}",
        "offline": True,
        "peer": peer_name,
        "user_message": f"{peer_name} đang offline hoặc đang ngủ — hãy đánh thức (WoL) hoặc chọn máy đang online.",
    }


def handle_fs_download(handler: Any, daemon_ref: Any, parsed: Any, pool: Any) -> None:
    """GET /remote/fs/download?peer=<P>&path=<PATH> — zero-RAM 256 KiB chunked streaming download."""
    qs = urllib.parse.parse_qs(parsed.query)
    force_local = (qs.get("local") or ["0"])[0] == "1"
    peer_q = "" if force_local else (qs.get("peer") or [""])[0].strip()
    path_q = (qs.get("path") or [""])[0].strip()
    if not path_q:
        handler._send_json(400, {"ok": False, "error": "missing_path"})
        return

    mm = daemon_ref.platform.mycelium
    if peer_q and peer_q.lower() != mm.node_name.lower():
        hop = _read_hop_count(qs, handler)
        if hop >= 2:
            handler._send_json(400, {"ok": False, "error": "max_relay_hops_exceeded"})
            return
        candidates = _candidate_routes(daemon_ref, peer_q, pool, hop=hop)
        if not candidates:
            handler._send_json(404, {"ok": False, "error": f"unknown_peer:{peer_q}"})
            return
        last_err = "peer_unreachable"
        for ep, sec, via_hub in candidates:
            route_flag = f"peer={urllib.parse.quote(peer_q, safe='')}&hop={hop + 1}" if via_hub else "local=1"
            fwd_path = f"/remote/fs/download?{route_flag}&path=" + urllib.parse.quote(path_q, safe="")
            hdrs: dict[str, str] = {}
            if sec:
                hdrs["X-Chimera-Peer-Auth"] = sec
            if via_hub:
                hdrs["X-Chimera-Relay-Hop"] = str(hop + 1)
            conn = None
            try:
                conn, prefix = _connect_peer_http(ep, connect_timeout=_CONNECT_TIMEOUT_S, io_timeout=30.0)
                conn.request("GET", prefix + fwd_path, headers=hdrs)
                resp = conn.getresponse()
                if resp.status != 200:
                    body = resp.read(4096)
                    conn.close()
                    handler._send_bytes(resp.status, resp.getheader("Content-Type") or "application/json", body)
                    return
                handler.send_response(200)
                handler.send_header("Content-Type", resp.getheader("Content-Type") or "application/octet-stream")
                cl = resp.getheader("Content-Length")
                if cl:
                    handler.send_header("Content-Length", cl)
                cd = resp.getheader("Content-Disposition")
                if cd:
                    handler.send_header("Content-Disposition", cd)
                fn_h = resp.getheader("X-Chimera-Filename")
                if fn_h:
                    handler.send_header("X-Chimera-Filename", fn_h)
                handler.send_header("Cache-Control", "no-store")
                handler.end_headers()
                while True:
                    chunk = resp.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    handler.wfile.write(chunk)
                conn.close()
                return
            except Exception as exc:
                last_err = str(exc)[:140]
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        pool.invalidate_peer(peer_q)
        handler._send_json(502, _offline_error_payload("download_proxy_failed", peer_q, last_err))
        return

    fp = Path(path_q).expanduser()
    if not fp.is_file():
        handler._send_json(404, {"ok": False, "error": f"file_not_found:{fp}"})
        return
    try:
        size = int(fp.stat().st_size)
        handler.send_response(200)
        handler.send_header("Content-Type", "application/octet-stream")
        handler.send_header("Content-Length", str(size))
        handler.send_header("Content-Disposition", _fmt_content_disp(fp.name))
        handler.send_header("X-Chimera-Filename", urllib.parse.quote(fp.name, safe=""))
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        with fp.open("rb") as fh:
            while True:
                chunk = fh.read(_CHUNK_SIZE)
                if not chunk:
                    break
                handler.wfile.write(chunk)
    except BrokenPipeError:
        pass
    except Exception as exc:
        try:
            handler._send_json(500, {"ok": False, "error": str(exc)[:140]})
        except Exception:
            pass


def handle_fs_upload(handler: Any, daemon_ref: Any, parsed: Any, pool: Any) -> None:
    """POST /remote/fs/upload?peer=<P>&dir=<DIR>&name=<NAME>&clip=<0|1> — zero-RAM streaming raw binary upload."""
    qs = urllib.parse.parse_qs(parsed.query)
    force_local = (qs.get("local") or ["0"])[0] == "1"
    peer_q = "" if force_local else (qs.get("peer") or [""])[0].strip()
    dir_q = (qs.get("dir") or [""])[0].strip()
    name_q = (qs.get("name") or [""])[0].strip()
    clip_q = (qs.get("clip") or ["0"])[0].strip() == "1"
    if not name_q:
        handler._send_json(400, {"ok": False, "error": "missing_name"})
        return
    try:
        clen = int(handler.headers.get("Content-Length") or "0")
    except ValueError:
        clen = -1
    if clen < 0 or clen > _MAX_STREAM_UPLOAD_BYTES:
        handler._send_json(413, {"ok": False, "error": f"invalid_content_length:{clen}"})
        return

    mm = daemon_ref.platform.mycelium
    if peer_q and peer_q.lower() != mm.node_name.lower():
        hop = _read_hop_count(qs, handler)
        if hop >= 2:
            handler._send_json(400, {"ok": False, "error": "max_relay_hops_exceeded"})
            return
        candidates = _candidate_routes(daemon_ref, peer_q, pool, hop=hop)
        if not candidates:
            handler._send_json(404, {"ok": False, "error": f"unknown_peer:{peer_q}"})
            return
        # Pick first reachable endpoint with fast-fail TCP connect and stream directly
        conn = None
        last_err = "peer_unreachable"
        for ep, sec, via_hub in candidates:
            route_flag = f"peer={urllib.parse.quote(peer_q, safe='')}&hop={hop + 1}" if via_hub else "local=1"
            fwd_q = (
                f"{route_flag}&name="
                + urllib.parse.quote(name_q, safe="")
                + "&dir="
                + urllib.parse.quote(dir_q, safe="")
                + ("&clip=1" if clip_q else "&clip=0")
            )
            hdrs = {
                "Content-Type": "application/octet-stream",
                "Content-Length": str(clen),
            }
            if sec:
                hdrs["X-Chimera-Peer-Auth"] = sec
            if via_hub:
                hdrs["X-Chimera-Relay-Hop"] = str(hop + 1)
            try:
                conn, prefix = _connect_peer_http(ep, connect_timeout=_CONNECT_TIMEOUT_S, io_timeout=120.0)
                conn.putrequest("POST", prefix + "/remote/fs/upload?" + fwd_q)
                for hk, hv in hdrs.items():
                    conn.putheader(hk, hv)
                conn.endheaders()
                break
            except Exception as exc:
                last_err = str(exc)[:140]
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                conn = None
        if conn is None:
            pool.invalidate_peer(peer_q)
            handler._send_json(502, _offline_error_payload("upload_proxy_connect_failed", peer_q, last_err))
            return
        try:
            rem = clen
            send_exc: Exception | None = None
            while rem > 0:
                buf = handler.rfile.read(min(_CHUNK_SIZE, rem))
                if not buf:
                    break
                try:
                    conn.send(buf)
                except OSError as exc:
                    send_exc = exc
                    break
                rem -= len(buf)
            try:
                resp = conn.getresponse()
            except Exception:
                if send_exc is not None:
                    raise send_exc
                raise
            body = resp.read(65536)
            conn.close()
            handler._send_bytes(resp.status, "application/json; charset=utf-8", body)
        except Exception as exc:
            try:
                conn.close()
            except Exception:
                pass
            handler._send_json(502, {"ok": False, "error": f"upload_proxy_stream_failed:{str(exc)[:140]}"})
        return

    # Local atomic streaming write + incremental SHA-256
    t0 = time.perf_counter()
    try:
        safe_name = _rc._safe_filename(name_q)
        target_dir = Path(dir_q).expanduser() if dir_q else _rc._inbox_dir()
        target_dir.mkdir(parents=True, exist_ok=True)
        if not target_dir.is_dir():
            handler._send_json(400, {"ok": False, "error": f"not_a_directory:{target_dir}"})
            return
        dst = target_dir / safe_name
        tmp = target_dir / f".{safe_name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
        h = hashlib.sha256()
        written = 0
        rem = clen
        try:
            with tmp.open("wb") as fh:
                while rem > 0:
                    buf = handler.rfile.read(min(_CHUNK_SIZE, rem))
                    if not buf:
                        break
                    fh.write(buf)
                    h.update(buf)
                    written += len(buf)
                    rem -= len(buf)
            if written != clen:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass
                handler._send_json(400, {"ok": False, "error": f"truncated_upload:{written}!={clen}"})
                return
            os.replace(tmp, dst)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
            raise
        dt = max(0.001, time.perf_counter() - t0)
        mbps = round((written / (1024.0 * 1024.0)) / dt, 2)
        sha = h.hexdigest()
        copied = False
        if clip_q:
            try:
                copied = bool(_rc.clipboard_set(str(dst.resolve())).get("ok"))
            except Exception:
                copied = False
        handler._send_json(
            200,
            {
                "ok": True,
                "node": mm.node_name,
                "filename": safe_name,
                "path": str(dst.resolve()),
                "bytes": written,
                "sha256": sha,
                "elapsed_s": round(dt, 3),
                "mbps": mbps,
                "path_copied": copied,
            },
        )
    except Exception as exc:
        handler._send_json(500, {"ok": False, "error": str(exc)[:160]})


def _update_job(job_id: str, **fields: Any) -> None:
    with _BEAM_LOCK:
        job = _BEAM_JOBS.get(job_id)
        if job is not None:
            job.update(fields)
            job["updated_at"] = round(time.time(), 3)


def list_beam_jobs(job_id: str = "") -> dict[str, Any]:
    with _BEAM_LOCK:
        if job_id:
            j = _BEAM_JOBS.get(job_id)
            if j is None:
                return {"ok": False, "error": f"unknown_job:{job_id}"}
            return {"ok": True, "job": dict(j)}
        items = [dict(_BEAM_JOBS[jid]) for jid in reversed(_BEAM_ORDER) if jid in _BEAM_JOBS]
        return {"ok": True, "count": len(items), "jobs": items[:20]}


def start_beam_job(
    daemon_ref: Any,
    pool: Any,
    *,
    src_peer: str,
    dst_peer: str,
    src_path: str,
    dst_dir: str = "",
    copy_clipboard: bool = False,
) -> dict[str, Any]:
    """Start async direct streaming transfer between any two CHIMERA nodes."""
    src_p = str(src_path or "").strip()
    if not src_p:
        return {"ok": False, "error": "missing_src_path"}
    mm = daemon_ref.platform.mycelium
    local_node = mm.node_name
    sp = str(src_peer or local_node).strip() or local_node
    dp = str(dst_peer or local_node).strip() or local_node
    fname = _rc._safe_filename(src_p)
    job_id = "beam_" + uuid.uuid4().hex[:10]
    now = round(time.time(), 3)
    job: dict[str, Any] = {
        "id": job_id,
        "status": "running",
        "src_peer": sp,
        "dst_peer": dp,
        "src_path": src_p,
        "dst_dir": str(dst_dir or "").strip(),
        "dst_path": "",
        "filename": fname,
        "total_bytes": 0,
        "sent_bytes": 0,
        "pct": 0.0,
        "mbps": 0.0,
        "sha256_src": "",
        "sha256_dst": "",
        "verified": False,
        "error": "",
        "started_at": now,
        "updated_at": now,
        "finished_at": 0.0,
    }
    with _BEAM_LOCK:
        _BEAM_JOBS[job_id] = job
        _BEAM_ORDER.append(job_id)
        while len(_BEAM_ORDER) > _BEAM_HISTORY_MAX:
            old = _BEAM_ORDER.pop(0)
            _BEAM_JOBS.pop(old, None)

    def _run_beam() -> None:
        t0 = time.perf_counter()
        src_conn: http.client.HTTPConnection | None = None
        dst_conn: http.client.HTTPConnection | None = None
        local_fh = None
        dst_fh = None
        tmp_dst: Path | None = None
        try:
            # 1) Open source stream (local file or remote HTTP download)
            if sp.lower() == local_node.lower():
                fp = Path(src_p).expanduser()
                if not fp.is_file():
                    raise FileNotFoundError(f"src_not_found:{fp}")
                total = int(fp.stat().st_size)
                local_fh = fp.open("rb")
                read_chunk = lambda: local_fh.read(_CHUNK_SIZE)
            else:
                cands_s = _candidate_routes(daemon_ref, sp, pool, hop=0)
                if not cands_s:
                    raise RuntimeError(f"unknown_src_peer:{sp}")
                resp_s = None
                last_e = "src_unreachable"
                for ep, sec_s, via_hub_s in cands_s:
                    rf_s = f"peer={urllib.parse.quote(sp, safe='')}&hop=1" if via_hub_s else "local=1"
                    dl_q = f"/remote/fs/download?{rf_s}&path=" + urllib.parse.quote(src_p, safe="")
                    hdr_s: dict[str, str] = {}
                    if sec_s:
                        hdr_s["X-Chimera-Peer-Auth"] = sec_s
                    if via_hub_s:
                        hdr_s["X-Chimera-Relay-Hop"] = "1"
                    try:
                        c, pfx = _connect_peer_http(ep, connect_timeout=_CONNECT_TIMEOUT_S, io_timeout=60.0)
                        c.request("GET", pfx + dl_q, headers=hdr_s)
                        r = c.getresponse()
                        if r.status == 200:
                            src_conn = c
                            resp_s = r
                            break
                        err_b = r.read(1024).decode("utf-8", errors="replace")
                        c.close()
                        last_e = f"src_http_{r.status}:{err_b[:120]}"
                    except Exception as exc:
                        last_e = str(exc)[:120]
                if resp_s is None:
                    raise RuntimeError(last_e)
                total = int(resp_s.getheader("Content-Length") or "0")
                read_chunk = lambda: resp_s.read(_CHUNK_SIZE)

            _update_job(job_id, total_bytes=total)

            # 2) Open destination stream (local atomic file or remote HTTP upload)
            dst_is_local = dp.lower() == local_node.lower()
            if dst_is_local:
                tdir = Path(dst_dir).expanduser() if str(dst_dir or "").strip() else _rc._inbox_dir()
                tdir.mkdir(parents=True, exist_ok=True)
                final_dst = tdir / fname
                tmp_dst = tdir / f".{fname}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
                dst_fh = tmp_dst.open("wb")
                write_chunk = dst_fh.write
            else:
                cands_d = _candidate_routes(daemon_ref, dp, pool, hop=0)
                if not cands_d:
                    raise RuntimeError(f"unknown_dst_peer:{dp}")
                last_e = "dst_unreachable"
                for ep, sec_d, via_hub_d in cands_d:
                    rf_d = f"peer={urllib.parse.quote(dp, safe='')}&hop=1" if via_hub_d else "local=1"
                    up_q = (
                        f"/remote/fs/upload?{rf_d}&name="
                        + urllib.parse.quote(fname, safe="")
                        + "&dir="
                        + urllib.parse.quote(str(dst_dir or "").strip(), safe="")
                        + ("&clip=1" if copy_clipboard else "&clip=0")
                    )
                    try:
                        c, pfx = _connect_peer_http(ep, connect_timeout=_CONNECT_TIMEOUT_S, io_timeout=180.0)
                        c.putrequest("POST", pfx + up_q)
                        c.putheader("Content-Type", "application/octet-stream")
                        c.putheader("Content-Length", str(total))
                        if sec_d:
                            c.putheader("X-Chimera-Peer-Auth", sec_d)
                        if via_hub_d:
                            c.putheader("X-Chimera-Relay-Hop", "1")
                        c.endheaders()
                        dst_conn = c
                        break
                    except Exception as exc:
                        last_e = str(exc)[:120]
                if dst_conn is None:
                    raise RuntimeError(last_e)
                write_chunk = dst_conn.send

            # 3) Pump 256 KiB chunks + incremental SHA-256 + live telemetry
            h_src = hashlib.sha256()
            sent = 0
            last_upd = t0
            while True:
                chunk = read_chunk()
                if not chunk:
                    break
                write_chunk(chunk)
                h_src.update(chunk)
                sent += len(chunk)
                now_p = time.perf_counter()
                if (now_p - last_upd) >= 0.12 or sent == total:
                    last_upd = now_p
                    dt = max(0.001, now_p - t0)
                    pct = round(min(100.0, (sent * 100.0 / total)) if total > 0 else 100.0, 1)
                    _update_job(
                        job_id,
                        sent_bytes=sent,
                        pct=pct,
                        mbps=round((sent / (1024.0 * 1024.0)) / dt, 2),
                    )

            sha_src = h_src.hexdigest()
            sha_dst = sha_src
            dst_path_str = ""
            if dst_is_local and dst_fh is not None and tmp_dst is not None:
                dst_fh.close()
                dst_fh = None
                os.replace(tmp_dst, final_dst)
                tmp_dst = None
                dst_path_str = str(final_dst.resolve())
                if copy_clipboard:
                    try:
                        _rc.clipboard_set(dst_path_str)
                    except Exception:
                        pass
            elif dst_conn is not None:
                resp_d = dst_conn.getresponse()
                raw_d = resp_d.read(65536)
                dst_conn.close()
                dst_conn = None
                if resp_d.status != 200:
                    raise RuntimeError(f"dst_http_{resp_d.status}:{raw_d.decode('utf-8', errors='replace')[:140]}")
                ans = json.loads(raw_d.decode("utf-8") or "{}")
                if not ans.get("ok"):
                    raise RuntimeError(str(ans.get("error") or "dst_upload_failed"))
                sha_dst = str(ans.get("sha256") or "")
                dst_path_str = str(ans.get("path") or "")

            dt = max(0.001, time.perf_counter() - t0)
            _update_job(
                job_id,
                status="done",
                sent_bytes=sent,
                total_bytes=max(total, sent),
                pct=100.0,
                mbps=round((sent / (1024.0 * 1024.0)) / dt, 2),
                sha256_src=sha_src,
                sha256_dst=sha_dst,
                verified=bool(sha_src and sha_src == sha_dst),
                dst_path=dst_path_str,
                finished_at=round(time.time(), 3),
            )
        except Exception as exc:
            _update_job(
                job_id,
                status="error",
                error=str(exc)[:180],
                finished_at=round(time.time(), 3),
            )
        finally:
            for obj in (local_fh, dst_fh, src_conn, dst_conn):
                if obj is not None:
                    try:
                        obj.close()
                    except Exception:
                        pass
            if tmp_dst is not None:
                try:
                    tmp_dst.unlink(missing_ok=True)
                except Exception:
                    pass

    threading.Thread(target=_run_beam, name=f"chimera-{job_id}", daemon=True).start()
    return {"ok": True, "job_id": job_id, "job": dict(job)}
