"""Query several versioned project views in one local call or loopback POST.

A view is scoped to the client conversation and the server process. Never retry a
failed call against another server or reinterpret an expired view as fresh data.
"""
from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path
from urllib.parse import urlsplit


class SourceViewError(RuntimeError):
    """The transport did not return a complete, unambiguous answer."""


def _check(ok, message):
    if not ok:
        raise SourceViewError(message)


def _unpack(results, expected):
    _check(isinstance(results, list) and len(results) == len(expected), "missing responses")
    found = {}
    for message in results:
        _check(isinstance(message, dict) and message.get("jsonrpc") == "2.0", "invalid response")
        ident = message.get("id")
        _check(type(ident) is int and ident in expected and ident not in found, "unexpected response id")
        result = message.get("result")
        _check(isinstance(result, dict) and "error" not in message, "RPC error")
        data = result.get("structuredContent")
        _check(isinstance(data, dict), "missing structured result")
        rows = data.get("results")
        if not rows and data.get("ok") is False and isinstance(data.get("error"), str):
            found[ident] = {"ok": False, "error": data["error"]}
            continue
        _check(isinstance(rows, list) and len(rows) == 1, "missing operation")
        row = rows[0]
        _check(isinstance(row, dict) and row.get("op") == "source_facts"
               and type(row.get("ok")) is bool, "unexpected operation")
        if row["ok"]:
            action, token = expected[ident]
            source = {"live": "disk", "refresh": "disk", "derive": "delta", "pinned": "snapshot"}
            _check(not result.get("isError") and data.get("ok") is True
                   and row.get("action") == action and row.get("source") == source.get(action)
                   and isinstance(row.get("summary"), dict)
                   and isinstance(row.get("snapshot_id"), str) and len(row["snapshot_id"]) == 32
                   and isinstance(row.get("snapshot_revision"), str) and len(row["snapshot_revision"]) == 64
                   and not any(row.get(k) for k in ("truncated", "omitted_for_wire_cap", "dedup_cached_in_context")),
                   "incomplete source result")
            if action == "pinned":
                _check(row["snapshot_id"] == token and row.get("disk_checked") == 0, "wrong snapshot")
        found[ident] = row
    return [found[ident] for ident in expected]


class SourceViews:
    """One explicit lab session. Use with a context manager and absolute project paths.

    No anchor means an in-process SourceFacts store. An explicit anchor always
    uses Chimera's local /mcp endpoint, including its JSON-RPC array support.
    """

    def __init__(self, anchor_url: str | None = None, *, conversation_id: str | None = None,
                 timeout: float = 55):
        self.scope = conversation_id if conversation_id is not None else "source-" + uuid.uuid4().hex
        if (not isinstance(self.scope, str) or not 1 <= len(self.scope) <= 256
                or self.scope.strip() != self.scope or self.scope in ("mcp", "default", "mcp-client")):
            raise ValueError("expected a distinct conversation id")
        self._guard = threading.Lock()
        self._closed = False
        self._store = self._conn = None
        self._sid = None
        self._next = 1
        self.posts = 0
        if anchor_url is None:
            from ..omega_spine.source_facts import SourceFacts
            self._store = SourceFacts()
        else:
            from http.client import HTTPConnection

            url = urlsplit(anchor_url)
            if (url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port
                    or url.username is not None or url.password is not None or url.path not in ("", "/")
                    or url.query or url.fragment):
                raise ValueError("expected an explicit http://127.0.0.1:port")
            self._conn = HTTPConnection("127.0.0.1", url.port, timeout=timeout)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        with self._guard:
            if self._conn is not None:
                self._conn.close()
            self._store = None
            self._closed = True

    def _post(self, payload, *, initialize=False, notify=False):
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        _check(len(raw) <= 1024 * 1024, "request is too large")
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self._sid:
            headers["Mcp-Session-Id"] = self._sid
        self._conn.request("POST", "/mcp", raw, headers)
        with self._conn.getresponse() as response:
            data = response.read(512 * 1024 + 1)
            _check(len(data) <= 512 * 1024, "response is too large")
            _check(response.status == (202 if notify else 200), f"unexpected HTTP status {response.status}")
            if initialize:
                self._sid = response.getheader("Mcp-Session-Id")
                _check(self._sid, "missing MCP session")
            if notify:
                return None
            return json.loads(data)

    def _send(self, batch, expected):
        if self._sid is None:
            init = self._post({
                "jsonrpc": "2.0", "method": "initialize", "id": 0,
                "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                           "clientInfo": {"name": "chimera-source-views", "version": "1"}},
            }, initialize=True)
            _check(isinstance(init, dict) and init.get("id") == 0 and "result" in init, "initialize failed")
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, notify=True)
        self.posts += 1
        return _unpack(self._post(batch), expected)

    def query(self, requests: list[dict]) -> list[dict]:
        """One item per project, e.g. [dict(repo=absolute_path, paths=['main.py'])].

        Results are returned in order, even if a server reorders replies. Check
        each row's ok field before reading its summary. Disk operations within
        an HTTP batch are sequential. Use independent connections for large scans.
        """
        if not isinstance(requests, list) or not 1 <= len(requests) <= 8:
            raise ValueError("expected one to eight project queries")
        prepared = []
        for request in requests:
            if not isinstance(request, dict) or "op" in request:
                raise ValueError("expected a source query")
            spec = dict(request)
            root = spec.pop("repo", None)
            if not isinstance(root, (str, Path)) or not Path(root).is_absolute():
                raise ValueError("expected an absolute project path")
            prepared.append((str(root), spec))

        with self._guard:
            _check(not self._closed, "client closed")
            if self._store is not None:
                return [self._store.query(repo, spec, scope=self.scope) for repo, spec in prepared]
            batch, expected = [], {}
            for repo, spec in prepared:
                ident = self._next
                self._next += 1
                expected[ident] = (spec.get("action", "live"), spec.get("snapshot_id"))
                args = {"repo": repo, "conversation_id": self.scope, "ops": [{"op": "source_facts", **spec}]}
                batch.append({"jsonrpc": "2.0", "id": ident, "method": "tools/call",
                              "params": {"name": "chimera_xray_batch", "arguments": args}})
            try:
                return self._send(batch, expected)
            except Exception:
                self._conn.close()
                self._sid = None
                raise
