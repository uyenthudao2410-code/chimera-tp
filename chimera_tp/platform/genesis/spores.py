"""Offline or pull-only public deltas. Distribution carries no peer inventory or trace."""

from __future__ import annotations

import json
import threading

from . import Rejected, canonical, decode, digest, encode, fields, hex_id
from .cells import INVALID_ABI, MAX_CELL
from .peers import exchange


class Commons:
    def __init__(self, service):
        self.s = service
        self.lock = threading.RLock()

    def list_cell(self, dg):
        raw = self.s.cells.read("commons", hex_id(dg))
        self.s.cells.verify_cell("commons", raw)
        if json.loads(raw)["author"] != self.s.auth.id:
            raise Rejected("only_own_commons_cells", 403)
        with self.lock:
            names = self.s.auth.get("shared_cells", [])
            if dg not in names:
                if len(names) >= 12:
                    raise Rejected("spore_cell_limit", 409)
                self.s.auth.set("shared_cells", [*names, dg])
        return {"digest": dg}

    def _public_policy(self, row):
        if not row:
            return None
        auth = self.s.auth
        stored = auth.get("spore_gain_proof", {})
        if stored.get("id") == row["id"]:
            return stored["policy"]
        if "live_baseline_ns" not in row:
            # Older builds retained a decision but did not persist the private live pair.
            return None
        from .spore_proof import run_proof
        entries, prior = row["entries"], row["baseline_entries"]
        evidence = [row["live_baseline_ns"], row["live_candidate_ns"]]
        proof = run_proof("prove", auth.id, entries, prior, evidence)
        policy = {"entries": entries, "baseline_entries": prior, "proof": proof}
        auth.set("spore_gain_proof", {"id": row["id"], "policy": policy})
        return policy

    def export(self):
        with self.lock:
            auth = self.s.auth
            state = self.s.evolution.snapshot()
            entries = state["cache_entries"]
            rows = state["proposals"]
            active = next((r for r in reversed(rows) if r["state"] == "active" and r["entries"] == entries), None)
            policy = self._public_policy(active)
            cells = {}
            for dg in auth.get("shared_cells", []):
                cells[dg] = encode(self.s.cells.read("commons", dg))
            antibodies = {dg: reason for dg in cells if (reason := auth.get("invalid_abi:" + dg)) in INVALID_ABI}
            data = {"policy": policy, "cells": cells, "antibodies": antibodies}
            stamp = digest(canonical(data))
            rev = auth.get("spore_revision", {"stamp": "", "n": 0})
            if rev["stamp"] != stamp:
                rev = {"n": rev["n"] + 1, "stamp": stamp}
                auth.set("spore_revision", rev)
            return auth.sign("spore", {"revision": rev["n"], **data})

    def ingest(self, record, source=None):
        if not isinstance(record, dict):
            raise Rejected("invalid_spore")
        author = hex_id(record.get("author"))
        pin = self.s.auth.pin(author)
        if source and source != author or pin["ring"] not in (1, 3):
            raise Rejected("untrusted_spore_publisher", 403)
        data = self.s.auth.verify(record, "spore", author)
        fields(data, ("revision", "policy", "cells"), ("antibodies",))
        rev = data["revision"]
        if type(rev) is not int or not 1 <= rev < 2**53 or not isinstance(data["cells"], dict) or len(data["cells"]) > 12:
            raise Rejected("invalid_spore_contents")
        with self.lock:
            state_key = "imported:" + author
            old = self.s.auth.get(state_key, {"revision": 0})
            checksum = digest(canonical(record))
            if rev <= old["revision"]:
                if old.get("digest") == checksum:
                    return {"revision": rev, "idempotent": True}
                raise Rejected("stale_or_conflicting_spore", 409)
            vetted = []
            for dg, value in data["cells"].items():
                raw = decode(value, MAX_CELL)
                if digest(raw) != hex_id(dg) or json.loads(raw).get("author") != author:
                    raise Rejected("invalid_spore_cell", 422)
                self.s.cells.verify_cell("commons", raw, commons=True)
                vetted.append(raw)
            antibodies = data.get("antibodies", {})
            if (not isinstance(antibodies, dict) or not antibodies.keys() <= data["cells"].keys() or
                    any(v not in INVALID_ABI for v in antibodies.values())):
                raise Rejected("invalid_abi_antibody")
            proposal = None
            if data["policy"] is not None:
                try:
                    policy = data["policy"]
                    if isinstance(policy, dict) and "proof" in policy:
                        from .spore_proof import run_proof
                        fields(policy, ("entries", "baseline_entries", "proof"))
                        run_proof("verify", author, policy["entries"], policy["baseline_entries"], policy["proof"])
                        proposal = self.s.evolution.offer_private(policy["entries"], policy["baseline_entries"])
                    else:
                        # Keep portable cells from old signed bundles. A new local trial supplies policy evidence.
                        proposal = {"qualified": False, "reason": "local_replay_required"}
                except Rejected as exc:
                    if str(exc) != "policy_baseline_changed":
                        raise
                    proposal = {"qualified": False, "reason": "policy_baseline_changed"}
            for raw in vetted:
                dg = self.s.cells.put("commons", raw)
                self.s.auth.set("commons:" + dg, True)
            self.s.auth.set_many({**{"invalid_abi:" + dg: reason for dg, reason in antibodies.items()},
                                  state_key: {"revision": rev, "digest": checksum}})
            return {"revision": rev, "cells": len(vetted), "proposal": proposal}

    def delta_since(self, revision):
        if type(revision) is not int or not 0 <= revision < 2**53:
            raise Rejected("invalid_spore_revision")
        record = self.export()
        return {"spore": record if record["body"]["revision"] > revision else None}

    def sync_personal(self, key):
        if self.s.mode != "federated" or self.s.auth.pin(key)["ring"] != 1:
            raise Rejected("personal_spore_required", 403)
        known = self.s.auth.get("imported:" + key, {"revision": 0})
        result = self.s.transport.call(key, "spore", {"after": known["revision"]}, timeout=5)
        fields(result, ("spore",))
        if self.s.mode == "federated" and result["spore"] is not None:
            return self.ingest(result["spore"], key)
        return {"idempotent": True}

    def pull(self, key):
        if self.s.mode != "spore_only":
            raise Rejected("spore_pull_requires_spore_only", 403)
        pin = self.s.auth.pin(key)
        if pin["ring"] != 3 or not pin["url"]:
            raise Rejected("expected_spore_source_with_origin", 403)
        # A fixed GET transmits no local key, manifest, cursor, samples or CAS identifiers.
        data = exchange(pin["url"] + "/v1/genesis/spore", timeout=3)
        if self.s.mode != "spore_only":
            raise Rejected("sovereignty_mode_changed", 403)
        return self.ingest(data, key)
