"""Scoped Mirage objects, signed cell packages and bounded execution in a disposable worker."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from pathlib import Path

from . import (
    Rejected,
    canonical,
    decode,
    digest,
    encode,
    fields,
    hex_id,
    integer,
    label,
)

MAX_BLOB = 1024**2
MAX_CELL = 50_000 - 1
INVALID_ABI = frozenset({"cell_imports_forbidden", "cell_requires_memory_and_run", "expected_run_i32_to_i32"})


class Cells:
    def __init__(self, authority, mirage):
        self.auth = authority
        self.mirage = mirage
        self.slot = threading.BoundedSemaphore(1)
        self.read_cache = None

    def put(self, project, raw):
        project = label(project)
        if len(raw) > MAX_BLOB:
            raise Rejected("object_too_large", 413)
        dg = digest(raw)
        with self.auth.lock:
            if not self.auth.owns(project, dg):
                count, total = self.auth.usage(project)
                if count >= 4096 or total + len(raw) > 256 * MAX_BLOB:
                    raise Rejected("project_cas_quota", 429)
            result = self.mirage().cas_put(raw_bytes=raw, logical_name="genesis",
                                           tag="genesis", replicate_to_vault=False)
            if result.get("digest") != dg:
                raise Rejected("mirage_write_failed", 503)
            self.auth.own(project, dg, len(raw))
        return dg

    def read(self, project, dg):
        if not self.auth.owns(label(project), dg):
            raise Rejected("scoped_object_missing", 404)
        loader = lambda: self._verified_read(dg)
        return self.read_cache(project, dg, loader) if self.read_cache else loader()

    def _verified_read(self, dg):
        try:
            raw = self.mirage().cas_read_local(dg, maximum=MAX_BLOB)
        except (ValueError, zlib.error) as exc:
            raise Rejected("cas_integrity_failed", 422) from exc
        if raw is None:
            raise Rejected("scoped_object_missing", 404)
        return raw

    def sign_cell(self, project, name, module):
        label(name)
        label(project)
        if not module.startswith(b"\x00asm\x01\x00\x00\x00"):
            raise Rejected("expected_wasm_v1_binary")
        body = {"abi": 1, "project": project, "name": name, "module": encode(module)}
        raw = canonical(self.auth.sign("cell", body))
        if len(raw) > MAX_CELL:
            raise Rejected("signed_cell_exceeds_50000_bytes", 413)
        return self.put(project, raw)

    def verify_cell(self, project, raw, *, commons=False):
        if len(raw) > MAX_CELL:
            raise Rejected("oversized_cell", 413)
        try:
            record = json.loads(raw)
        except (UnicodeError, ValueError) as exc:
            raise Rejected("invalid_cell_package") from exc
        if not isinstance(record, dict):
            raise Rejected("invalid_cell_package")
        author = hex_id(record.get("author"))
        if author != self.auth.id:
            pin = self.auth.pin(author)
            if pin["ring"] == 2 and pin["project"] != project:
                raise Rejected("cell_project_denied", 403)
            if pin["ring"] == 3 and (not commons and not self.auth.get("commons:" + digest(raw))):
                raise Rejected("unapproved_commons_cell", 403)
        body = self.auth.verify(record, "cell", author)
        fields(body, ("abi", "name", "module", "project"))
        if body["abi"] != 1 or body["project"] != project:
            raise Rejected("cell_abi_or_scope_mismatch", 403)
        label(body["name"])
        if not decode(body["module"], MAX_CELL).startswith(b"\x00asm\x01\x00\x00\x00"):
            raise Rejected("invalid_wasm_module")
        return body

    def run(self, project, cell, source, budget, *, guest=False, input_bytes=None):
        spec = self.verify_cell(project, self.read(project, cell))
        data = self.read(project, source) if input_bytes is None else input_bytes
        verdict = self.auth.get("invalid_abi:" + cell)
        if verdict in INVALID_ABI:
            raise Rejected(verdict, 422)
        memory = integer(budget["memory_mib"], 1, 32, "memory_mib")
        fuel = integer(budget["fuel"], 1000, 10_000_000, "fuel")
        timeout = budget["wall_ms"] / 1000
        deadline = time.monotonic() + timeout
        # Local verifiers share the one worker with other completed shards. Guests never queue.
        if not self.slot.acquire(timeout=0 if guest else timeout):
            raise Rejected("sandbox_busy", 429)
        try:
            cmd = [sys.executable, "-I", str(Path(__file__).with_name("wasm_worker.py")), "--framed"]
            limits = {"module": spec["module"], "input_bytes": len(data), "memory_mib": memory, "fuel": fuel}
            if guest and sys.platform.startswith("linux"):
                from .guarded_worker import command
                cmd = command("--framed")
            env = {k: os.environ[k] for k in ("SystemRoot", "TMP", "TEMP", "PATH", "LANG",
                   "PROCESSOR_ARCHITECTURE", "PROCESSOR_ARCHITEW6432", "XDG_RUNTIME_DIR",
                   "DBUS_SESSION_BUS_ADDRESS", "HOME") if k in os.environ}
            try:
                # Inherited file handles carry large blobs without base64 copies or pipe-reader threads.
                with tempfile.TemporaryFile() as source_file, tempfile.TemporaryFile() as result_file:
                    source_file.write(canonical(limits) + b"\n")
                    source_file.write(data)
                    source_file.seek(0)
                    del data
                    proc = subprocess.run(cmd, stdin=source_file, stdout=result_file, stderr=subprocess.DEVNULL,
                                          check=False, timeout=max(0, deadline - time.monotonic()), env=env,
                                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    if proc.returncode:
                        raise Rejected("sandbox_or_peer_guard_unavailable", 503)
                    result_file.seek(0)
                    response = json.loads(result_file.readline(1024))
                    raw = result_file.read(MAX_BLOB + 1)
            except subprocess.TimeoutExpired as exc:
                raise Rejected("sandbox_deadline", 504) from exc
            except OSError as exc:
                raise Rejected("sandbox_unavailable", 503) from exc
            except Rejected:
                raise
            except (ValueError, UnicodeError) as exc:
                raise Rejected("invalid_worker_response", 502) from exc
            if not isinstance(response, dict):
                raise Rejected("invalid_worker_response", 502)
            if response.get("error") in INVALID_ABI:
                self.auth.set("invalid_abi:" + cell, response["error"])
            if "error" in response:
                raise Rejected(str(response["error"]), 503 if response["error"] in {
                    "wasmtime_unavailable", "receiver_guard_deferred"} else 422)
            if len(raw) > MAX_BLOB or response.get("output_bytes") != len(raw):
                raise Rejected("invalid_worker_response", 502)
            return raw, integer(response.get("fuel_used"), 0, fuel, "fuel_used")
        finally:
            self.slot.release()
