"""Local worker handoffs. SHA-256 is an integrity check, not author authentication."""

from __future__ import annotations

import hashlib
import json
import mmap
import os
import re
import struct
import tempfile
from pathlib import Path

from ....native import vsa_encode_10k_fast
from .policy import Plan, text_windows

_HEADER = struct.Struct("<4sII")
_MAX_RECORD = 1 << 20
_SHA = re.compile("[0-9a-f]{64}")
_TAG = re.compile(r"[A-Za-z0-9_./+-]{1,64}")


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _token(value):
    if not isinstance(value, str) or not _TAG.fullmatch(value):
        raise ValueError("expected a short identifier, not a transcript")
    return value


def _checked_path(root, name):
    rel = Path(name)
    path = (root / rel).resolve(strict=True)
    if rel.anchor or not path.is_relative_to(root) or not path.is_file():
        raise ValueError("invalid invariant path")
    return path


def _files(repo, names):
    root = Path(repo).resolve(strict=True)
    result = {}
    for name in names:
        with _checked_path(root, name).open("rb") as fh:
            result[Path(name).as_posix()] = hashlib.file_digest(fh, "sha256").hexdigest()
    if not result:
        raise ValueError("at least one file invariant required")
    return result


class Fleet:
    """Private cache directory shared by local workers. Only a digest goes over NXLR.

    The immutable record holds the decision, toolchain, lease reference, file
    invariants and 10,016-bit VSA vector. A worker reads by digest even after
    notification loss. A lease ID references the caller's existing file lease.
    """

    def __init__(self, directory, *, ring=None, workspace=None, akashic=None):
        self.root = Path(directory)
        self.root.mkdir(parents=True, exist_ok=True)
        self.ring = ring
        self.workspace = workspace
        self.akashic = akashic

    def _path(self, digest):
        if not _SHA.fullmatch(digest):
            raise ValueError("invalid contract ID")
        return self.root / (digest + ".lkv")

    def seal(self, repo, files, *, decision, environment, lease, previous=None, diff=""):
        if not decision.strip() or len(decision.encode()) > 65536 or len(diff.encode()) > 4096:
            raise ValueError("missing decision or oversized handoff")
        if previous is not None:
            self.read(previous)
        body = _canonical({
            "decision": decision,
            "environment": _token(environment),
            "lease": _token(lease),
            "files": _files(repo, files),
            "previous": previous,
            "diff": diff,
        })
        vector = vsa_encode_10k_fast(decision)
        blob = _HEADER.pack(b"LKV0", len(body), len(vector)) + body + vector
        if len(blob) > _MAX_RECORD:
            raise ValueError("record too large")
        digest = _digest(blob)
        dest = self._path(digest)
        # Publish a closed, fully written inode. Concurrent identical producers
        # can never replace an existing record or expose a partial header.
        with tempfile.TemporaryDirectory(dir=self.root) as folder:
            temp = Path(folder) / "sealed"
            temp.write_bytes(blob)
            try:
                os.link(temp, dest)
            except FileExistsError:
                self.read(digest)
        hint = {"format": "LKV0", "sha256": digest}
        notice = self.ring.publish("kv_hint", hint) if self.ring is not None else None
        if self.workspace is not None:
            self.workspace.publish(kind="kv_hint", summary="LKV0 " + digest, source="ouroboros",
                                   item_id=digest, meta=hint)
        return {**hint, "bytes": len(blob), "notice": notice}

    def read(self, digest, *, repo=None):
        with self._path(digest).open("rb") as fh:
            if not _HEADER.size <= os.fstat(fh.fileno()).st_size <= _MAX_RECORD:
                raise ValueError("record size")
            with mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                blob = mm[:]
        return self.unpack(blob, digest, repo=repo)

    @staticmethod
    def unpack(blob, digest, *, repo=None):
        """Apply the same integrity and freshness checks to inline and mapped deliveries."""
        if not _HEADER.size <= len(blob) <= _MAX_RECORD or _digest(blob) != digest:
            raise ValueError("contract digest mismatch")
        magic, size, vsa_len = _HEADER.unpack_from(blob)
        if magic != b"LKV0" or vsa_len != 1252 or _HEADER.size + size + vsa_len != len(blob):
            raise ValueError("invalid contract")
        item = json.loads(blob[_HEADER.size:-vsa_len])
        if repo is not None and _files(repo, item["files"]) != item["files"]:
            raise ValueError("stale file invariants")
        return item, blob[-vsa_len:]

    def attend(self, digest, repo, plan: Plan):
        """Fixed decision prefix plus only the latest local diff, when allowed."""
        item, vector = self.read(digest, repo=repo)
        return {
            "sha256": digest,
            "prefix": item["decision"],
            "windows": text_windows(item["decision"], plan),
            "recent_diff": item["diff"] if plan.keep_previous else "",
            "vsa": vector,
            "corrections": self._corrections(digest),
        }

    def _corrections(self, digest):
        if self.akashic is None:
            return []
        items = self.akashic.thread_tail(source_kind="ouroboros", thread_id=digest)
        result = []
        for item in items:
            evidence = item["meta"]["evidence_sha256"]
            body = item["text"].encode()
            event = _digest(bytes.fromhex(digest + evidence) + body)
            if len(body) > 200 or item["locator"] != event + "#w0":
                raise ValueError("unbound correction")
            result.append({"text": item["text"], "event": event, "evidence_sha256": evidence})
        return result

    def feedback(self, digest, *, assumption, observed, patch, evidence: bytes):
        """Append one bounded correction to the matching thread. Do not ingest logs."""
        self.read(digest)
        if not evidence:
            raise ValueError("counterexample evidence required")
        if self.akashic is None:
            raise ValueError("missing append-only sink")
        delta = _canonical({"a": _token(assumption), "y": _token(observed), "d": _token(patch)})
        if len(delta) > 200:
            raise ValueError("correction exceeds the 200-byte budget")
        receipt = _digest(evidence)
        event = _digest(bytes.fromhex(digest + receipt) + delta)
        result = self.akashic.append_raw_turn(
            source_kind="ouroboros", source_path=digest, source_locator=event, thread_id=digest,
            turn_idx=0, text=delta.decode(), role="tool", meta={"evidence_sha256": receipt},
        )
        return {"event": event, "contract": digest, "evidence_sha256": receipt,
                "text": delta.decode(), "bytes": len(delta), "inserted": result["inserted"]}
