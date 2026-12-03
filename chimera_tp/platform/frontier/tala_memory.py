"""Keep verbatim evidence and typed facts separate from branch-specific interpretations and Sheaf cycle audits."""

from __future__ import annotations

import json
import math

from .sheaf_cohomology import GraphSheaf
from .tala_delta import digest
from .tala_spine import canonical, scope


def _fields(fields):
    if not isinstance(fields, dict) or len(fields) > 128:
        raise ValueError("expected a record of up to 128 fields")
    if any(not isinstance(k, str) or not k or len(k) > 160 for k in fields):
        raise ValueError("invalid fact field")
    canonical(fields)


def _label(value, label, limit=128):
    if not isinstance(value, str) or not 1 <= len(value.encode("utf-8")) <= limit:
        raise ValueError("invalid " + label)
    return value


def _scaled_delta(delta) -> tuple[int, int]:
    """Convert int/finite float delta into exact integer coefficient within GraphSheaf bounds."""
    if type(delta) is int:
        if abs(delta) > 10**6:
            raise ValueError("delta exceeds sheaf integer bound")
        return delta, 1
    if type(delta) is float and math.isfinite(delta):
        scaled = int(round(delta * 1000.0))
        if abs(scaled) > 10**6:
            raise ValueError("scaled delta exceeds sheaf integer bound")
        return scaled, 1000
    raise ValueError("delta must be a finite int or float")


class FactMemory:
    def __init__(self, rom, namespace):
        self.rom = rom
        self.stream = scope("facts", namespace)
        self.namespace = namespace

    def record(self, name, evidence, facts):
        _fields(facts)
        if not isinstance(evidence, bytes):
            raise ValueError("expected original evidence bytes")
        original = canonical(dict(evidence_sha256=digest(evidence), fields=facts))
        pins = self.rom.pin_many(self.stream, [("e:" + name, evidence), ("f:" + name, original)])
        return dict(fact_sha256=pins["f:" + name], evidence_sha256=pins["e:" + name])

    def from_mnemosyne(self, cortex, memory_id, facts, *, repo_root):
        """Pin the exact stored (already scrubbed) record from this workspace."""
        from pathlib import Path

        row = cortex.get_memory(memory_id)
        if not row or not row["repo"] or Path(row["repo"]).resolve() != Path(repo_root).resolve():
            raise KeyError("Mnemosyne record not found in this workspace")
        fields = {
            "source_memory_id": row["memory_id"],
            "source_tier": row["tier"],
            "source_valid_from": row["valid_from"],
            "observations": facts,
        }
        _fields(facts)
        return self.record(memory_id, row["content"].encode("utf-8"), fields)

    def _verified_fact(self, name):
        fact_id = self.rom.anchor(self.stream, "f:" + name)
        fact = json.loads(self.rom.get(fact_id))
        evidence = self.rom.get(self.rom.anchor(self.stream, "e:" + name))
        if digest(evidence) != fact["evidence_sha256"]:
            raise ValueError("fact evidence failed verification")
        return fact_id, fact, evidence

    def interpret(self, name, branch, epoch, claims, note=""):
        _fields(claims)
        if type(epoch) is not int or not 1 <= epoch < 2**32 or not isinstance(note, str):
            raise ValueError("invalid epoch or note")
        _label(branch, "branch")
        fact_id, fact, _ = self._verified_fact(name)
        witnesses, unverified = {}, []
        for key, observed in claims.items():
            if key not in fact["fields"]:
                unverified.append(key)
                continue
            mismatch = canonical(observed) != canonical(fact["fields"][key])
            if mismatch:
                sheaf = GraphSheaf(
                    ["original", "reading"],
                    [
                        dict(id="fact", tail="original", head="reading", offset=0),
                        dict(id="claim", tail="original", head="reading", offset=1),
                    ],
                ).analyze()
                witnesses[key] = dict(
                    original=fact["fields"][key],
                    claim=observed,
                    obstruction=sheaf["witness"],
                )
        entry = dict(
            branch=branch,
            epoch=epoch,
            fact_sha256=fact_id,
            claims=claims,
            note=note,
            unverified=sorted(unverified),
            conflicts=witnesses,
        )
        # Pin a small interpretation for this branch/epoch. Replays are idempotent
        # and an old interpretation can never replace the anchor or another epoch.
        key = canonical([name, branch, epoch]).decode()
        stage = self.rom.pin_many(scope("interpretations", self.namespace), [(key, canonical(entry))])[key]
        return dict(interpretation_sha256=stage, **entry)

    def record_transition(
        self,
        name: str,
        *,
        branch: str,
        epoch: int,
        metric: str,
        src_state: str,
        dst_state: str,
        delta: int | float,
        note: str = "",
    ) -> dict:
        """Record an oriented relative claim (x[dst] - x[src] = delta) anchored to an immutable fact."""
        _label(name, "name")
        _label(branch, "branch")
        _label(metric, "metric")
        _label(src_state, "src_state")
        _label(dst_state, "dst_state")
        if src_state == dst_state:
            raise ValueError("transition endpoints must be distinct")
        if type(epoch) is not int or not 1 <= epoch < 2**32 or not isinstance(note, str):
            raise ValueError("invalid epoch or note")
        _scaled_delta(delta)
        fact_id, _, _ = self._verified_fact(name)
        entry = dict(
            schema="chimera.tala.transition.v1",
            name=name,
            fact_sha256=fact_id,
            branch=branch,
            epoch=epoch,
            metric=metric,
            src_state=src_state,
            dst_state=dst_state,
            delta=delta,
            note=note,
        )
        t_stream = scope("transitions:" + name + ":" + metric, self.namespace)
        edge_key = f"{branch}@{epoch}:{src_state}->{dst_state}"
        sha = self.rom.pin_many(t_stream, [(edge_key, canonical(entry))])[edge_key]
        return dict(transition_sha256=sha, edge_id=edge_key, **entry)

    def audit_cycles(self, name: str, *, metric: str, cut_budget: int = 128) -> dict:
        """Run genuine multi-vertex GraphSheaf cohomology over all branch/epoch transitions for (name, metric)."""
        _label(name, "name")
        _label(metric, "metric")
        fact_id, _, _ = self._verified_fact(name)
        t_stream = scope("transitions:" + name + ":" + metric, self.namespace)
        rows = self.rom.db.execute(
            "SELECT name, id FROM anchors WHERE stream=? ORDER BY name",
            (t_stream,),
        ).fetchall()
        transitions = []
        for edge_id, obj_id in rows:
            transitions.append((edge_id, json.loads(self.rom.get(obj_id))))
        if not transitions:
            return dict(
                ok=True,
                name=name,
                metric=metric,
                fact_sha256=fact_id,
                vertices=0,
                edges=0,
                consistent=True,
                h0_dimension=0,
                h1_dimension=0,
                pairwise_conflicts=[],
                non_local_cycle_detected=False,
                minimum_cut=[],
                witness=None,
            )

        # Determine common integer scale (1 if all ints, 1000 if any finite float)
        uses_float = any(type(item["delta"]) is float for _, item in transitions)
        scale = 1000 if uses_float else 1
        nodes_set = []
        seen_nodes = set()
        edges = []
        pair_map: dict[tuple[str, str], list[tuple[str, int]]] = {}
        for edge_id, item in transitions:
            s, d = item["src_state"], item["dst_state"]
            for v in (s, d):
                if v not in seen_nodes:
                    seen_nodes.add(v)
                    nodes_set.append(v)
            val = int(round(item["delta"] * scale))
            if abs(val) > 10**6:
                raise ValueError("scaled transition delta exceeds sheaf bound")
            edges.append(dict(id=edge_id, tail=s, head=d, offset=val))
            pair_map.setdefault((s, d), []).append((edge_id, val))

        pairwise_conflicts = []
        for (s, d), vals in sorted(pair_map.items()):
            distinct = {v for _, v in vals}
            if len(distinct) > 1:
                pairwise_conflicts.append(
                    dict(src_state=s, dst_state=d, edge_ids=[eid for eid, _ in vals], scaled_deltas=sorted(distinct))
                )

        analysis = GraphSheaf(nodes_set, edges).analyze(cut_budget=cut_budget)
        consistent = bool(analysis["consistent"])
        return dict(
            ok=True,
            name=name,
            metric=metric,
            fact_sha256=fact_id,
            scale=scale,
            vertices=len(nodes_set),
            edges=len(edges),
            nodes=nodes_set,
            consistent=consistent,
            h0_dimension=analysis["h0_dimension"],
            h1_dimension=analysis["h1_dimension"],
            pairwise_conflicts=pairwise_conflicts,
            non_local_cycle_detected=(not consistent and len(pairwise_conflicts) == 0),
            minimum_cut=analysis["minimum_cut"],
            cut_search_complete=analysis.get("cut_search_complete", True),
            witness=analysis["witness"],
        )

    def audit_mnemosyne_workspace(self, cortex, *, repo_root, limit: int = 32) -> dict:
        """Shadow-anchor immutable workspace veto/decision records from live MnemosyneCortex."""
        from pathlib import Path

        target_root = Path(repo_root).resolve()
        rows = cortex.list_memories(status="active", limit=max(1, min(int(limit), 128)))
        anchored = 0
        verified = 0
        skipped = 0
        for row in rows:
            raw_repo = row.get("repo") or ""
            if not raw_repo:
                skipped += 1
                continue
            try:
                if Path(raw_repo).resolve() != target_root:
                    skipped += 1
                    continue
            except OSError:
                skipped += 1
                continue
            mid = row["memory_id"]
            try:
                self._verified_fact(mid)
                verified += 1
            except KeyError:
                self.from_mnemosyne(
                    cortex,
                    mid,
                    {"tier": row.get("tier", ""), "status": row.get("status", "active")},
                    repo_root=target_root,
                )
                anchored += 1
        return dict(
            ok=True,
            repo_root=str(target_root),
            anchored_new=anchored,
            verified_existing=verified,
            skipped_other_repos=skipped,
        )

    def evidence(self, name):
        return self.rom.get(self.rom.anchor(self.stream, "e:" + name))
