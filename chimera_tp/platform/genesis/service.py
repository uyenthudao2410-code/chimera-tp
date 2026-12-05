"""GENESIS orchestration on the existing anchor. No host commands are accepted in an intent."""

from __future__ import annotations

import sys
import time
from urllib.parse import urlsplit

from . import Rejected, decode, digest, encode, fields, hex_id, label
from .capability import CapabilityProbe, Membership, hardware_labels
from .cells import MAX_BLOB, MAX_CELL, Cells
from .evolution import Evolution, replay
from .intent import capable, contract, submit
from .peers import PeerLink
from .spores import Commons
from .trust import Authority
from .workers import WorkerGroup


class Genesis:
    def __init__(self, root, mesh, mirage, *, start_worker=True, discovery_port=None, probe=None,
                 phantom_route_resolver=None):
        self.mesh = mesh
        self.phantom_route_resolver = phantom_route_resolver
        # First enrollment can probe hardware while SQLite durably creates the identity.
        fresh = not (root / "authority.sqlite3").exists()
        self.probe = probe or (CapabilityProbe(root) if fresh else None)
        startup = WorkerGroup(1, "genesis-first-probe") if fresh else None
        try:
            if startup:
                first = startup.submit(self.probe.sample)
            self.auth = Authority(root)
            labels = self.auth.get("labels", {})
            if self.probe is None or labels:
                self.probe = CapabilityProbe(root, labels)
            elif startup:
                first.result()
        finally:
            if startup:
                startup.close()
        self.members = Membership(self.auth.id, fossil_path=root / "peer_fossils.json")
        self.cells = Cells(self.auth, mirage)
        self.evolution = Evolution(self.auth)
        self.cells.read_cache = self.evolution.read
        self.commons = Commons(self)
        self.background = WorkerGroup(1, "genesis-night")
        self.work = None
        self.last_sample = self.last_trial = self.last_pull = float("-inf")
        self.last_outcome = None
        self.discovery = None
        if start_worker and discovery_port is not None:
            from .discovery import LocalLink
            self.discovery = LocalLink(self, discovery_port)
        self.transport = PeerLink(self) if start_worker else None

    @property
    def mode(self):
        return self.mesh.mode

    def _peer_fallbacks(self, pins):
        list_peers = getattr(self.mesh, "list_peers", None)
        if not callable(list_peers):
            return {}
        try:
            mesh_peers = list_peers() or []
        except Exception:
            return {}
        by_host = {}
        for mp in mesh_peers:
            if not isinstance(mp, dict) or not mp.get("name"):
                continue
            for cand in (mp.get("lan_ip"), mp.get("tailscale_ip")):
                if cand:
                    by_host[str(cand).strip().lower()] = mp
            for ep in mp.get("endpoints") or []:
                h = (urlsplit(str(ep)).hostname or "").strip().lower()
                if h:
                    by_host[h] = mp
        out = {}
        for pin in pins:
            if pin.get("ring") != 1 or not pin.get("url"):
                continue
            host = (urlsplit(str(pin["url"])).hostname or "").strip().lower()
            mp = by_host.get(host)
            if not mp:
                continue
            caps = [str(c) for c in (mp.get("capabilities") or [])]
            role = str(mp.get("role") or "")
            t = {
                "os": "linux" if role == "hub" else "windows",
                "arch": "",
                "cpu_threads": int(mp.get("cpu_threads") or 0) or None,
                "tools": [],
            }
            if "quadro_k4000" in caps:
                t["gpu_tier"] = "cuda_old"
                t["vram_gb"] = 3.0
            out[pin["key"]] = {"name": str(mp["name"]), "tensor": t}
        return out

    def rows(self):
        pins = self.auth.peers()
        return self.members.rows(
            self.mesh.node_name,
            self.probe.sample(),
            pins,
            self.mode,
            fallbacks=self._peer_fallbacks(pins),
        )

    def status(self):
        rows = self.rows()
        evolution = self.evolution.snapshot()
        evolution["mesh_signals"] = self.evolution.mesh_signals(
            n["id"] for n in rows if not n["local"] and n["online"] and n["ring"] == 1)
        routes = self.transport.route_snapshot() if self.transport else {}
        return {"ok": True, "protocol": "chimera.genesis.v29", "identity": self.auth.id, "mode": self.mode,
                 "peer_routes": {n["id"]: routes[n["id"]] for n in rows if n["id"] in routes},
                "nodes": [{k: v for k, v in n.items() if k != "grant"} for n in rows],
                "topology": self.members.elect(rows), "evolution": evolution,
                "last_replay": self.last_outcome, "candidates": self.discovery.candidates() if self.discovery else [],
                "discovery_error": self.discovery.last_error if self.discovery else None}

    def beacon(self, pin):
        data = {"name": self.mesh.node_name if pin["ring"] == 1 else self.auth.id[:12],
                "tensor": self.probe.sample(), "grant": self.auth.grant(pin) if pin["ring"] == 2 else None}
        if pin["ring"] == 1:
            seen = self.evolution.peer_signals.get(pin["key"])
            data["friction"] = self.evolution.summary_for(seen[3] if seen else None)
        return data

    def observe_intent(self, cell, source, ms, size, error=""):
        self.evolution.observe(cell + source, ms=ms, bytes_out=size, error=error)

    @staticmethod
    def idle(t):
        return (t.get("power") != "battery" and t.get("cpu_pct") is not None and t["cpu_pct"] < 25 and
                (t.get("power") == "24x7" or (t.get("idle_s") or 0) >= 1800))

    def night(self):
        hour = time.localtime().tm_hour
        return hour >= 22 or hour < 6

    def trial(self, *, manual=False):
        with self.evolution.lock:
            samples = list(self.evolution.reads)
            entries = self.evolution.cache.entries
            has_friction = any(self.evolution.signals.values())
        if not has_friction:
            raise Rejected("no_observed_friction", 409)
        nodes = self.rows()
        # A signed numeric trace is sufficient. Only personal, idle members receive it.
        candidates = [n for n in nodes if n["online"] and n["ring"] == 1 and not n["local"]
                      and self.idle(n["tensor"])]
        report = None
        source = "local"
        if self.night():
            for n in candidates:
                try:
                    report = self.transport.call(n["id"], "replay", {"samples": samples, "baseline": entries}, 8)
                    source = "personal_peer"
                    break
                except Rejected:
                    continue
        if report is None:
            if not manual and not (self.night() and self.idle(nodes[0]["tensor"])):
                raise Rejected("awaiting_idle_night", 409)
            report = replay(samples, entries)
        self.last_outcome = self.evolution.offer(report, source=source)
        return self.last_outcome

    def maintenance(self):
        self.evolution.tick()
        now = time.monotonic()
        if now - self.last_sample >= 15:
            self.last_sample = now
            t = self.probe.sample()
            temp = t.get("temp_c")
            ram, cpu = t.get("ram_pct") or 0, t.get("cpu_pct") or 0
            if ram >= 85 or cpu >= 90 or (temp is not None and temp >= 75):
                self.evolution.observe("host_resources", ram_pct=ram, cpu_pct=cpu, temp_c=temp or 0)
        if self.work and not self.work.done():
            return
        if self.work:
            try:
                self.work.result()
            except (OSError, ValueError, RuntimeError) as exc:
                self.last_outcome = {"deferred": str(exc)[:128]}
            self.work = None
        if self.mode in ("spore_only", "federated") and now - self.last_pull >= 300:
            if self.mode == "spore_only":
                sources = [p["key"] for p in self.auth.peers() if p["ring"] == 3 and p["url"]]
            else:
                members = self.members.rows(self.mesh.node_name, {}, self.auth.peers(), self.mode)
                sources = [n["id"] for n in members if not n["local"] and n["online"] and n["ring"] == 1]
            if sources:
                self.last_pull = now
                self.work = self.background.submit(self._pull_sources, sources)
                return
        if self.night() and now - self.last_trial >= 300:
            self.last_trial = now
            if self.evolution.reads and any(self.evolution.signals.values()):
                self.work = self.background.submit(self.trial)

    def _pull_sources(self, sources):
        for key in sources:
            try:
                if self.mode == "federated":
                    self.commons.sync_personal(key)
                elif self.mode == "spore_only":
                    self.commons.pull(key)
            except Rejected as exc:
                self.last_outcome = {"deferred": str(exc)}

    def execute_on(self, node, spec, index):
        source = spec["io_cas"]["inputs"][index]
        project, cell, budget = spec["project"], spec["cell"], spec["disruption_budget"]
        if node["local"]:
            if not capable(self.probe.sample(), spec["needs"], budget):
                raise Rejected("local_capacity_changed", 409)
            return self.cells.run(project, cell, source, budget)
        pin = self.auth.pin(node["id"])
        if spec["privacy"] == "local_only" or pin["ring"] != node["ring"]:
            raise Rejected("trust_or_privacy_changed", 403)
        if pin["ring"] == 2 and (spec["privacy"] != "zk_sandbox" or pin["project"] != project):
            raise Rejected("project_denied", 403)
        hdr = {"project": project, "grant": node.get("grant")}
        key = node["id"]
        prepare = self.transport.call(key, "missing", {**hdr, "digests": [cell, source]})
        missing = prepare.get("missing")
        if not isinstance(missing, list) or len(missing) > 2 or not all(d in (cell, source) for d in missing):
            raise Rejected("invalid_object_request", 403)
        for dg in missing:
            raw = self.cells.read(project, dg)
            self.transport.call(key, "put", {**hdr, "digest": dg, "data": encode(raw)})
        # Only this shard's references travel on the control plane.
        check = spec["verifier"]
        verifier = {"blake2s": [check["blake2s"][index]]} if "blake2s" in check else check
        remote = {**spec, "io_cas": {"inputs": [source]}, "verifier": verifier}
        result = self.transport.call(key, "run", {**hdr, "intent": remote}, budget["wall_ms"] / 1000 + 2)
        dg = hex_id(result.get("output"))
        response = self.transport.call(key, "get", {**hdr, "digest": dg})
        raw = decode(response.get("data"), MAX_BLOB)
        if digest(raw) != dg:
            raise Rejected("wire_output_digest_mismatch", 422)
        return raw, result["fuel_used"]

    def peer(self, wire):
        if self.mode != "federated":
            raise Rejected("federation_off", 403)
        pin, msg = self.auth.unseal(wire)
        try:
            result = self._action(pin, msg["action"], msg["body"])
        except Rejected as exc:
            result = {"error": str(exc), "status": exc.status}
        return self.auth.seal(pin["key"], msg["action"], result, msg["nonce"])[0]

    def _action(self, pin, action, body):
        if not isinstance(body, dict):
            raise Rejected("invalid_peer_payload")
        if action == "relay":
            return self.transport.forward(pin, body)
        if action == "heartbeat":
            self.transport.accept(pin, body, 0 if pin["key"] == self.auth.id else
                                  self.members.seen.get(pin["key"], {}).get("rtt_ms", 1000))
            return self.beacon(pin)
        if action == "spore":
            fields(body, ("after",))
            if pin["ring"] != 1:
                raise Rejected("personal_spore_required", 403)
            return self.commons.delta_since(body["after"])
        if action == "replay":
            if pin["ring"] != 1 or not self.night() or not self.idle(self.probe.sample()):
                raise Rejected("replay_requires_idle_personal_night", 403)
            fields(body, ("samples", "baseline"))
            if sys.platform.startswith("linux"):
                from .guarded_worker import guarded_replay
                return guarded_replay(body["samples"], body["baseline"])
            return replay(body["samples"], body["baseline"])
        if action not in ("missing", "put", "get", "run"):
            raise Rejected("unsupported_peer_action", 403)
        project = label(body.get("project"))
        self.auth.check_grant(pin, project, body.get("grant"))
        if action == "missing":
            values = body.get("digests")
            if not isinstance(values, list) or len(values) > 2:
                raise Rejected("invalid_missing_request")
            return {"missing": [dg for dg in values if not self.auth.owns(project, hex_id(dg))]}
        if action == "put":
            raw = decode(body.get("data"), MAX_BLOB)
            if digest(raw) != hex_id(body.get("digest")):
                raise Rejected("wire_input_digest_mismatch", 422)
            return {"digest": self.cells.put(project, raw)}
        if action == "get":
            return {"data": encode(self.cells.read(project, body.get("digest")))}
        spec = contract(body.get("intent"))
        budget = spec["disruption_budget"]
        if (project != spec["project"] or spec["privacy"] == "local_only" or
                len(spec["io_cas"]["inputs"]) != 1 or (pin["ring"] == 2 and
                (spec["privacy"] != "zk_sandbox" or budget["memory_mib"] > pin["memory_mib"]
                 or budget["fuel"] > pin["fuel"]))):
            raise Rejected("peer_budget_or_privacy_denied", 403)
        if not capable(self.probe.sample(), spec["needs"], budget):
            raise Rejected("receiver_capacity_changed", 409)
        raw, fuel = self.cells.run(project, spec["cell"], spec["io_cas"]["inputs"][0], budget, guest=True)
        return {"output": self.cells.put(project, raw), "fuel_used": fuel}

    def dispatch(self, method, path, body):
        if path == "/v1/genesis/triad-plan" and method in ("GET", "POST"):
            from .triad_planner import plan_triad_offload

            return plan_triad_offload(self.rows(), body if method == "POST" else None)
        if method == "GET":
            if path == "/v1/genesis/capability":
                return {"tensor": self.probe.sample(), "node": self.mesh.node_name, "identity_ready": True}
            if path == "/v1/genesis/status":
                return self.status()
            if path == "/v1/genesis/spore":
                return self.commons.export()
        elif method == "POST":
            if path == "/v1/genesis/peer":
                return self.peer(body)
            if path == "/v1/intent/submit":
                return submit(self, body)
            if path == "/v1/genesis/enroll":
                fields(body, ("key", "ring"), ("url", "project", "memory_mib", "fuel"))
                return self.auth.enroll(**body)
            if path == "/v1/genesis/revoke":
                self.auth.revoke(body.get("key"))
                return {"ok": True}
            if path == "/v1/genesis/labels":
                labels = hardware_labels(body)
                self.auth.set("labels", labels)
                self.probe = CapabilityProbe(self.probe.root, labels)
                return self.probe.sample()
            if path == "/v1/genesis/cas/put":
                return {"digest": self.cells.put(body.get("project", "personal"), decode(body.get("data"), MAX_BLOB))}
            if path == "/v1/genesis/cas/get":
                return {"data": encode(self.cells.read(body.get("project", "personal"), body.get("digest")))}
            if path == "/v1/genesis/cells/sign":
                dg = self.cells.sign_cell(body.get("project", "personal"), body.get("name"),
                                          decode(body.get("wasm"), MAX_CELL))
                return {"digest": dg}
            if path == "/v1/genesis/observe":
                fields(body, ("key",), ("ms", "error", "bytes_out", "misses", "cpu_pct", "ram_pct", "temp_c"))
                return {"signals": self.evolution.observe(**body)}
            if path == "/v1/genesis/friction-proposals":
                fields(body, (), ("max_proposals", "rep_threshold", "latency_threshold"))
                return {"ok": True, "auto_activated": False,
                        "proposals": self.evolution.synthesize_friction_proposals(**body)}
            if path == "/v1/genesis/replay":
                return self.trial(manual=True)
            if path in ("/v1/genesis/approve", "/v1/genesis/cancel"):
                return self.evolution.decide(body.get("id"), path.endswith("/approve"))
            if path == "/v1/genesis/spore/import":
                return self.commons.ingest(body)
            if path == "/v1/genesis/spore/pull":
                return self.commons.pull(body.get("key"))
            if path == "/v1/genesis/spore/share-cell":
                return self.commons.list_cell(body.get("digest"))
        raise Rejected("unknown_genesis_route", 404)

    def close(self):
        if self.discovery:
            self.discovery.close()
        if self.transport:
            self.transport.close()
        self.background.close()
        self.auth.close()
