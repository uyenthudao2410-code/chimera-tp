"""Finite categories, functor laws and natural transformations for read-only audit projections."""

from __future__ import annotations

class FiniteCategory:
    """Arrows are name -> [source, target]; composite triples are [first, then, result]."""

    def __init__(self, objects, arrows, identities, composition):
        if not 1 <= len(objects) <= 32 or not 1 <= len(arrows) <= 64 or len(composition) > 4096:
            raise ValueError("category exceeds finite verification bound")
        self.objects = set(objects)
        if len(self.objects) != len(objects) or set(identities) != self.objects:
            raise ValueError("object names and total identities are required")
        self.arrows = {k: tuple(v) for k, v in arrows.items()}
        self.identities = dict(identities)
        for pair in self.arrows.values():
            if len(pair) != 2 or not set(pair) <= self.objects:
                raise ValueError("ill-typed arrow")
        for obj, identity in identities.items():
            if self.arrows.get(identity) != (obj, obj):
                raise ValueError("ill-typed identity")
        self.comp = {}
        successors = {f: [] for f in arrows}
        for f, g, h in composition:
            if (f, g) in self.comp or f not in arrows or g not in arrows or h not in arrows:
                raise ValueError("unknown or duplicated composition")
            a, b = self.arrows[f]
            c, d = self.arrows[g]
            if b != c or self.arrows[h] != (a, d):
                raise ValueError("ill-typed composition")
            self.comp[f, g] = h
            successors[f].append(g)
        for f, (a, b) in self.arrows.items():
            if self.comp.get((identities[a], f)) != f or self.comp.get((f, identities[b])) != f:
                raise ValueError("identity law failed")
            if set(successors[f]) != {g for g, (c, _) in self.arrows.items() if c == b}:
                raise ValueError("incomplete composition table")
        for f in arrows:
            for g in successors[f]:
                for h in successors[g]:
                    if self.comp[self.comp[f, g], h] != self.comp[f, self.comp[g, h]]:
                        raise ValueError("associativity failed")


def _functor(source, target, mapping):
    objects, arrows = mapping["objects"], mapping["arrows"]
    if set(objects) != source.objects or set(arrows) != set(source.arrows):
        raise ValueError("functor must be total on objects and arrows")
    for a, fa in objects.items():
        if fa not in target.objects or arrows[source.identities[a]] != target.identities[fa]:
            raise ValueError("functor identity law failed")
    for f, (a, b) in source.arrows.items():
        if target.arrows.get(arrows[f]) != (objects[a], objects[b]):
            raise ValueError("functor endpoint law failed")
    for (f, g), fg in source.comp.items():
        if target.comp[arrows[f], arrows[g]] != arrows[fg]:
            raise ValueError("functor composition law failed")


def naturality(source, target, before, after, components):
    """Compare both paths of every square, including parallel arrows with identical endpoints."""
    c, d = FiniteCategory(**source), FiniteCategory(**target)
    _functor(c, d, before)
    _functor(c, d, after)
    if set(components) != c.objects:
        raise ValueError("one component per object required")
    for a, eta in components.items():
        if d.arrows.get(eta) != (before["objects"][a], after["objects"][a]):
            raise ValueError("natural component has wrong endpoints")
    violations = []
    for f, (a, b) in c.arrows.items():
        left = d.comp[before["arrows"][f], components[b]]
        right = d.comp[components[a], after["arrows"][f]]
        if left != right:
            violations.append(dict(arrow=f, left=left, right=right))
    return dict(ok=not violations, squares=len(c.arrows), violations=violations)


def project_trace(receipt, stage):
    """Prefix of one certified execution in the Audit category; composition is concatenation."""
    stages = ("admitted", "executed", "sealed")
    if stage not in stages:
        raise ValueError("unknown trace stage")
    p, cert = receipt["payload"], receipt["certificate"]
    events = [("peer_guard", p["admission"]), ("IVC", cert["receipt"]), ("SOUL", p["source"])]
    return events[:stages.index(stage)+1]


def audit_proposal(proposal, admission, *, node):
    """Bind guard provenance, Frontier verification and SOUL law identity into a commuting trace."""
    from ..bios.soul import CHIMERA_ACTIVE_LAWS
    from .godel_engine import verify
    from .integer_rewrites import digest

    # Compatible with peer_guard.assess: a denial or unknown guard result blocks transfer.
    if not isinstance(admission, dict) or (admission.get("accepted") is not True or
            admission.get("decision") != "accept") or not verify(proposal):
        return dict(ok=False, error="unverified_source_or_admission")
    if not isinstance(node, str) or not node:
        raise ValueError("expected a source node identity")
    bound = {"payload": {"admission": dict(node=node, snapshot_sha256=digest(admission)),
                         "source": dict(source_sha256=proposal["payload"]["source"]["file_sha256"],
                                        laws_sha256=digest(CHIMERA_ACTIVE_LAWS))},
             "certificate": proposal["certificate"]}
    stages = ["admitted", "executed", "sealed"]
    views = [project_trace(bound, stage) for stage in stages]
    # In the free path category there is a unique composite for each path;
    # the audit arrows are event sequences with equality tested on their digests.
    first, second = views[1][len(views[0]):], views[2][len(views[1]):]
    direct = views[2][len(views[0]):]
    return dict(ok=first+second == direct and views[0]+first+second == views[2],
                identity_preserved=views[0]+[] == views[0], events=views[2],
                receipt_sha256=proposal["receipt_sha256"], projection_sha256=digest(views[2]),
                sovereignty="review_only", auto_activated=False)


def adjunction(source, target, left, right, unit, counit):
    """Check both naturality laws and triangle identities for an explicit F ⊣ G."""
    c, d = FiniteCategory(**source), FiniteCategory(**target)
    _functor(c, d, left)
    _functor(d, c, right)

    def identity(cat):
        return dict(objects={x: x for x in cat.objects}, arrows={f: f for f in cat.arrows})

    def compose(f, g):
        return {k: {a: g[k][b] for a, b in f[k].items()} for k in ("objects", "arrows")}

    eta = naturality(source, source, identity(c), compose(left, right), unit)
    eps = naturality(target, target, compose(right, left), identity(d), counit)
    failures = []
    for x, fx in left["objects"].items():
        if d.comp[left["arrows"][unit[x]], counit[fx]] != d.identities[fx]:
            failures.append(["left", x])
    for y, gy in right["objects"].items():
        if c.comp[unit[gy], right["arrows"][counit[y]]] != c.identities[gy]:
            failures.append(["right", y])
    return dict(ok=eta["ok"] and eps["ok"] and not failures, unit=eta, counit=eps,
                triangle_violations=failures)


def compile_adapter(operations, path, *, input_type):
    """Compile a small typed path to an inspectable integration plan. No dynamic source code."""
    if not isinstance(input_type, str) or not input_type or len(operations) > 64 or len(path) > 64:
        raise ValueError("invalid adapter signature or path length")
    current = input_type
    for name in path:
        op = operations[name]
        if (op["input"] != current or not isinstance(op["output"], str) or not op["output"] or
                op["capability"] not in {"transport", "kv_prefix", "egress", "tropical", "pearl", "landauer"}):
            raise ValueError(f"invalid adapter arrow {name}")
        current = op["output"]
    return dict(ok=True, input_type=input_type, output_type=current,
                steps=[operations[name]["capability"] for name in path])


def run_adapter(plan, value, *, fallback, attached=None):
    """Bind a compiled path to application functions. Select each implementation before executing."""
    handlers = [fallback[name] for name in plan["steps"]]
    selected = [(attached or {}).get(name, default) for name, default in zip(plan["steps"], handlers)]
    for fn in selected:
        value = fn(value)
    return value

def substrate_bindings(client):
    """Local Python API. Each input record contains per-capability arguments in requests.

    Results accumulate under results. A denied constraint terminates the path before
    downstream effects. Network calls are available only to the attaching application.
    """
    from dataclasses import asdict
    from math import isfinite

    from .causal_koopman import PearlCausalEngine
    from .coprime_kv_swarm import CanonicalKvPrefixCompiler
    from .tropical_calculus import ArrivalCurve, ServiceCurve, ZeroViolationAdmissionController

    def prefix(agent_id, blocks):
        result = CanonicalKvPrefixCompiler().compile_request(agent_id, blocks)
        result["blocks"] = [asdict(block) for block in result["blocks"]]
        return result

    def admit(candidate, service, active=(), deadline_ms=8.33):
        server = ServiceCurve(**service)
        background, proposed = [ArrivalCurve(**f) for f in active], ArrivalCurve(**candidate)
        values = [v for flow in (*background, proposed) for v in (flow.rate, flow.burst)]
        if (not isfinite(server.rate) or server.rate <= 0 or not 0 < deadline_ms <= 8.33 or
                any(not isfinite(v) or v < 0 for v in [server.latency_s, *values])):
            raise ValueError("invalid service or arrival envelope")
        controller = ZeroViolationAdmissionController(server=server, deadline_ms=deadline_ms)
        decision = controller.evaluate_admission(background, proposed)
        # The adapter has no shaper. Both defer and shaped admission must stop this unshaped path.
        if decision["action"] != "admit_direct":
            raise ValueError("Tropical admission requires deferral or shaping")
        return decision

    def bind(name, operation):
        def step(record):
            result = operation(**record["requests"][name])
            if isinstance(result, dict) and result.get("ok") is False:
                raise ValueError(f"{name} declined: {result.get('error', 'unavailable')}")
            return {**record, "results": {**record.get("results", {}), name: result}}
        return step

    return {name: bind(name, operation) for name, operation in {
        "transport": lambda **p: client.frontier_dispatch("xxxiv_transport", **p),
        "kv_prefix": prefix,
        "egress": client.fetch,
        "tropical": admit,
        "pearl": PearlCausalEngine().analyze_backdoor,
        "landauer": lambda **p: client.frontier_dispatch("xxxiv_reuse", **p),
    }.items()}


