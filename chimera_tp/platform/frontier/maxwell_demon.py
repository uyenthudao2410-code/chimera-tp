"""Opt-in reuse of deterministic byte results, scoped by input, toolchain and principal."""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import time
import zlib
from contextlib import closing
from pathlib import Path

from .. import guarded_cas
from ..agent_workspace import file_lock
from .sketch_iblt_proof import InvertibleBloomLookupTable

_LIMIT = 4 * 1024 * 1024


def work_key(operation, input_bytes, *, environment, scope, parameters=None):
    if not all(isinstance(v, str) and v.strip() for v in (operation, environment, scope)):
        raise ValueError("operation, immutable environment and scope are required")
    params = dict(operation_params=parameters, environment=environment, scope=scope,
                  input_sha256=hashlib.sha256(input_bytes).hexdigest())
    # The same canonicalizer is used by the guarded build transport.
    json.dumps(params, allow_nan=False)
    return guarded_cas.compute_step_input_digest(operation, params, [])


def _decode(blob, digest, size):
    if type(size) is not int or not 0 <= size <= _LIMIT or len(blob) > _LIMIT+65536:
        raise ValueError("crystal size outside supported bounds")
    decoder = zlib.decompressobj()
    raw = decoder.decompress(blob, size+1)
    if len(raw) != size or not decoder.eof or decoder.unused_data:
        raise ValueError("invalid compressed crystal")
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("result SHA-256 mismatch")
    return raw


class LandauerHarvester:
    """Durable per-workspace index sharing the guarded build BLAKE2s object format."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.locks = self.root / "landauer-leases"
        self.locks.mkdir(parents=True, exist_ok=True)
        self.db = self.root / "landauer.sqlite3"
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS crystals (
                work TEXT PRIMARY KEY, object TEXT NOT NULL, sha256 TEXT NOT NULL,
                bytes INTEGER NOT NULL, compute_ns INTEGER NOT NULL)""")

    def _row(self, key):
        with closing(sqlite3.connect(self.db)) as conn:
            return conn.execute("SELECT object, sha256, bytes, compute_ns FROM crystals WHERE work=?",
                                (key,)).fetchone()

    def _store(self, key, obj, digest, size, duration, blob):
        guarded_cas._publish(self.root, obj, blob)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("INSERT INTO crystals VALUES(?,?,?,?,?)", (key, obj, digest, size, duration))

    def get_or_compute(self, operation, inputs, compute, *, environment, scope, parameters=None):
        """compute(inputs) must be pure for the supplied operation, parameters and environment."""
        key = work_key(operation, inputs, environment=environment, scope=scope, parameters=parameters)
        with file_lock(self.locks/key, wait=True):
            row = self._row(key)
            if row is None:
                start = time.perf_counter_ns()
                raw = compute(inputs)
                duration = time.perf_counter_ns()-start
                if not isinstance(raw, bytes) or len(raw) > _LIMIT:
                    raise ValueError("a pure result must be bytes up to 4 MiB")
                blob = zlib.compress(raw)
                obj, digest = guarded_cas._cas_id(blob), hashlib.sha256(raw).hexdigest()
                self._store(key, obj, digest, len(raw), duration, blob)
            else:
                obj, digest, size, duration = row
                blob = guarded_cas._read(guarded_cas._object(self.root, obj), obj)
                raw = _decode(blob, digest, size)
        return raw, dict(hit=row is not None, work_sha256=key, output_sha256=digest, object_blake2s=obj,
                         bytes=len(raw), stored_bytes=len(blob), producer_wall_ns=duration)

    def inventory(self):
        with closing(sqlite3.connect(self.db)) as conn:
            return [r[0] for r in conn.execute("SELECT work FROM crystals ORDER BY work")]

    def export(self, key):
        row = self._row(key)
        if row is None:
            raise KeyError(key)
        obj, digest, size, duration = row
        blob = guarded_cas._read(guarded_cas._object(self.root, obj), obj)
        _decode(blob, digest, size)
        return dict(work_sha256=key, output_sha256=digest, object_blake2s=obj, bytes=size,
                    producer_wall_ns=duration), blob

    def receive(self, manifest, blob, *, expected_work, expected_output):
        """Importer receives the expected digests through a trusted, independent channel."""
        if not all(isinstance(k, str) and re.fullmatch("[0-9a-f]{64}", k)
                   for k in (expected_work, expected_output)):
            raise ValueError("invalid expected digests")
        if (manifest["work_sha256"], manifest["output_sha256"]) != (expected_work, expected_output):
            raise ValueError("crystal provenance mismatch")
        if guarded_cas._cas_id(blob) != manifest["object_blake2s"]:
            raise ValueError("compressed object mismatch")
        _decode(blob, expected_output, manifest["bytes"])
        duration = manifest["producer_wall_ns"]
        if type(duration) is not int or not 0 <= duration < 2**63:
            raise ValueError("invalid producer duration")
        with file_lock(self.locks/expected_work, wait=True):
            row = self._row(expected_work)
            if row is not None:
                if row[1] != expected_output:
                    raise ValueError("immutable result conflict")
                self.export(expected_work)
                return False
            self._store(expected_work, manifest["object_blake2s"], expected_output,
                        manifest["bytes"], duration, blob)
            return True


def reuse_build_step(root, operation, payload, *, scope, parameters=None):
    """Cache one explicit, deterministic build step using the production CAS transform."""
    if operation not in ("zlib_compress", "xor_scale") or not isinstance(payload, bytes) or len(payload) > 2**20:
        raise ValueError("expected a supported build transform and <= 1 MiB input")
    parameters = dict(parameters or {})
    if set(parameters) - ({"level"} if operation == "zlib_compress" else {"mask"}):
        raise ValueError("unknown build parameter")
    env = hashlib.sha256(Path(guarded_cas.__file__).read_bytes()).hexdigest()+"/"+zlib.ZLIB_RUNTIME_VERSION

    def run(raw):
        block = {"rel_path": "input", "size": len(raw), "digest": guarded_cas._cas_id(raw)}
        output, _, _, _ = guarded_cas.execute_deterministic_cas_op(operation, parameters, [block], lambda _: raw)
        return output

    return LandauerHarvester(root).get_or_compute(operation, payload, run, environment=env,
                                                  scope=scope, parameters=parameters)


def reconcile(left, right, *, cells=128):
    """Plan one IBLT subtraction. Resolve compact IDs against full work hashes before transfer."""
    if type(cells) is not int or not 16 <= cells <= 4096 or max(len(left), len(right)) > 16384:
        raise ValueError("invalid inventory size")
    keys = {}
    tables = []
    for manifest in (left, right):
        table = InvertibleBloomLookupTable(cells)
        for digest in set(manifest):
            if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
                raise ValueError("expected a SHA-256 work key")
            short = int(digest[:16], 16)
            if keys.setdefault(short, digest) != digest:
                return dict(ok=False, error="compact_id_collision")
            table.insert(short)
        tables.append(table)
    diff = tables[0].subtract(tables[1]).peel()
    if not diff["ok"]:
        return dict(ok=False, error="iblt_capacity", retry_with_more_cells=True)
    return dict(ok=True, only_left=sorted(keys[k] for k in diff["only_in_a"]),
                only_right=sorted(keys[k] for k in diff["only_in_b"]), sketch_bytes=diff["wire_bytes"])


def energy_accounting(*, recompute_j=None, reuse_j=None, cluster_j=None):
    """Counterfactual energy avoided on matched hits divided by metered window energy."""
    values = (recompute_j, reuse_j, cluster_j)
    if any(v is not None and (type(v) not in (int, float) or not math.isfinite(v) or v < 0)
           for v in values):
        raise ValueError("energy must be finite and nonnegative")
    if None in values or cluster_j == 0:
        return dict(ok=True, available=False, avoided_j=None, reuse_ratio=None)
    avoided = recompute_j-reuse_j
    return dict(ok=True, available=True, avoided_j=avoided, reuse_ratio=avoided/cluster_j)
