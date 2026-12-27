"""Cooperative paging for immutable, caller-owned workspace artifacts only."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from ...bios.autophagy import _compress_payload, _decompress_payload


def _hash(data):
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True, slots=True)
class Page:
    sha256: str
    length: int
    codec: str
    data: bytes

    @classmethod
    def wrap(cls, raw):
        if not isinstance(raw, bytes):
            raise TypeError("LastPage only accepts immutable bytes")
        return cls(_hash(raw), len(raw), "raw", raw)

    def checked(self, raw):
        if not isinstance(raw, bytes) or len(raw) != self.length or _hash(raw) != self.sha256:
            raise ValueError("artifact does not match its receipt")
        return raw

    def read(self, fetch):
        if self.codec == "capsule":
            raw = fetch(self.sha256)
        elif self.codec == "raw":
            raw = self.data
        else:
            raw = _decompress_payload(self.codec, self.data)
        return self.checked(raw)

    def pack(self):
        if self.codec != "raw":
            return self
        codec, data = _compress_payload(self.data)
        if len(data) >= len(self.data):
            return self
        self.checked(_decompress_payload(codec, data))
        return Page(self.sha256, self.length, codec, data)

    def crystallize(self, fetch):
        if self.codec == "capsule":
            return self
        if fetch is not None:
            try:
                self.checked(fetch(self.sha256))
            except (OSError, LookupError, ValueError):
                pass
            else:
                return Page(self.sha256, self.length, "capsule", b"")
        # No verified backing store. Never drop the last recoverable copy.
        return self.pack()


class LastPage:
    """One owner, three zones. 'fetch' resolves a digest in a caller-owned local CAS."""

    def __init__(self, repo, trails, *, fetch=None, edge_bytes=65536):
        if type(edge_bytes) is not int or edge_bytes < 0:
            raise ValueError("invalid transition budget")
        self.repo = str(repo)
        self.trails = trails
        self.fetch = fetch
        self.edge_bytes = edge_bytes
        self.order = []
        self.pages = {}

    def focus(self, name, artifacts=None):
        if artifacts is None:
            # Materialize everything before committing a focus change.
            artifacts = {key: page.read(self.fetch) for key, page in self.pages[name].items()}
        if not name or not artifacts:
            raise ValueError("empty workspace")
        active = {key: Page.wrap(raw) for key, raw in artifacts.items()}
        order = [name] + [item for item in self.order if item != name]
        new = {name: active}
        if len(order) > 1:
            edge = order[1]
            prior = self.pages[edge]
            ranked = self.trails.predict_trail_prefetch(self.repo, name)
            budget = self.edge_bytes
            keep = set()
            for item in ranked:
                key = item["path"]
                if key in prior and prior[key].length <= budget:
                    keep.add(key)
                    budget -= prior[key].length
            new[edge] = {
                key: Page.wrap(page.read(self.fetch)) if key in keep else page.pack()
                for key, page in prior.items()
            }
        for i, old in enumerate(order[2:], start=2):
            prior = self.pages[old]
            new[old] = ({key: p.crystallize(self.fetch) for key, p in prior.items()}
                        if i == 2 else prior)
        self.pages, self.order = new, order
        return artifacts

    def receipt(self):
        return [
            {
                "name": name, "zone": ("active", "transition", "cold")[min(index, 2)],
                "raw_bytes": sum(p.length for p in self.pages[name].values()),
                "resident_payload_bytes": sum(len(p.data) for p in self.pages[name].values()),
                "artifacts": {k: {"sha256": p.sha256, "codec": p.codec}
                              for k, p in self.pages[name].items()},
            }
            for index, name in enumerate(self.order)
        ]
