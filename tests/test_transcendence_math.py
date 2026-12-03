"""Independent graph, transport, telemetry and ultrametric oracles for Part XXXIV."""

from fractions import Fraction
from itertools import combinations, permutations, product
from math import exp, pi
from random import Random

import pytest

from chimera_tp.platform.frontier.noether_invariant import discover, discover_from_exports, inspect_frames
from chimera_tp.platform.frontier.padic_cortex import PadicIndex
from chimera_tp.platform.frontier.sheaf_cohomology import GraphSheaf
from chimera_tp.platform.frontier.wasserstein_fluid import fisher_rao, proximal_step, sinkhorn, telemetry_costs


def _edge(a, b, offset=0):
    return dict(id=a+b, tail=a, head=b, offset=offset)


def _consistent(nodes, edges):
    """Separate graph traversal oracle for unit restriction maps."""
    adjacency = {n: [] for n in nodes}
    for e in edges:
        a, b, delta = e["tail"], e["head"], e["offset"]
        adjacency[a].append((b, delta))
        adjacency[b].append((a, -delta))
    potential = {}
    for root in nodes:
        if root in potential:
            continue
        potential[root] = 0
        queue = [root]
        while queue:
            x = queue.pop()
            for y, delta in adjacency[x]:
                v = potential[x]+delta
                if y in potential:
                    if potential[y] != v:
                        return False
                else:
                    potential[y] = v
                    queue.append(y)
    return True


def test_sheaf_cycle_faces_and_witness():
    nodes = list("abc")
    edges = [_edge("a", "b", 1), _edge("b", "c", 1), _edge("c", "a", -2)]
    g = GraphSheaf(nodes, edges)
    r = g.analyze()
    assert r["consistent"] and r["h1_dimension"] == 1
    assert r["h0_basis"] == [["1", "1", "1"]]
    assert r["laplacian"] == [[2, -1, -1], [-1, 2, -1], [-1, -1, 2]]
    assert g.diffuse(dict(a=5, b=-3, c=8), steps=16)["residual_linf"] < 1e-8
    face = {e["id"]: 1 for e in edges}
    assert GraphSheaf(nodes, edges, [face]).analyze()["h1_dimension"] == 0
    edges[2]["offset"] = 1
    graph = GraphSheaf(nodes, edges)
    r = graph.analyze()
    assert not r["consistent"] and r["nonzero_obstruction_class"]
    w = [Fraction(r["witness"]["edge_weights"].get(e["id"], 0)) for e in edges]
    assert all(sum(a*b for a, b in zip(col, w)) == 0 for col in zip(*graph.delta))
    assert sum(a*b for a, b in zip(graph.offsets, w)) == Fraction(r["witness"]["offset_pairing"]) != 0
    assert not GraphSheaf(nodes, edges, [face]).analyze()["offset_is_cocycle"]
    with pytest.raises(ValueError):
        GraphSheaf(nodes, edges, [{"ab": 1}])


def test_sheaf_matches_minimum_cut_oracle_even_for_two_disjoint_conflicts():
    rng = Random(91)
    nodes = list("abcd")
    for _ in range(32):
        edges = [_edge(a, b, rng.randrange(-2, 3)) for a, b in combinations(nodes, 2)]
        r = GraphSheaf(nodes, edges).analyze()
        optimum = next(len(cut) for size in range(7) for cut in combinations(range(6), size)
                       if _consistent(nodes, [e for i, e in enumerate(edges) if i not in cut]))
        assert r["consistent"] == (optimum == 0)
        assert len(r["minimum_cut"]) == optimum
    self_loops = [_edge("a", "a", 1), _edge("b", "b", -1)]
    r = GraphSheaf(nodes, self_loops).analyze(cut_budget=1)
    assert not r["cut_search_complete"] and r["minimum_cut"] is None


def test_sheaf_weights_isolated_node_and_affine_section():
    g = GraphSheaf(["x", "y", "z"], [dict(_edge("x", "y", 3), tail_map=0, head_map=2)])
    r = g.analyze()
    assert r["section"]["y"] == "3/2" and r["h0_dimension"] == 2
    assert g.diffuse(dict(x=8, y=2, z=9), steps=2)["values"] == {"x": 8, "y": 1.5, "z": 9}


def test_transport_matches_independent_binary_analytic_solution():
    rng = Random(2070)
    for _ in range(32):
        c = [[rng.random()*10 for _ in range(2)] for _ in range(2)]
        epsilon = rng.uniform(.4, 1.9)
        expected = .5/(1+exp((c[0][0]+c[1][1]-c[0][1]-c[1][0])/(2*epsilon)))
        r = sinkhorn([.5]*2, [.5]*2, c, epsilon=epsilon)
        assert r["ok"] and abs(r["plan"][0][0]-expected) < 1e-9
        assert r["residual_linf"] <= 1e-8


def test_transport_hall_cut_deadline_boundary_forbidden_edges_and_zero_mass():
    c = [[1, None, None], [2, None, None], [None, 1, 2]]
    assert sinkhorn([.4, .3, .3], [.4, .3, .3], c)["error"] == "infeasible_support"
    r = sinkhorn([.5, .5], [.5, .5], [[0, None], [0, 3]])
    assert r["plan"] == [[.5, 0], [0, .5]]
    r = sinkhorn([0, 1], [1, 0], [[None, None], [1000000, None]], epsilon=.00001)
    assert r["plan"] == [[0, 0], [1, 0]]
    r = sinkhorn([.6, .4], [.2, .8], [[0, 8], [6, 0]], max_iterations=1)
    assert r["error"] == "iteration_limit" and r["plan"] is None


def test_sinkhorn_kkt_condition_on_rectangular_problem():
    c = [[4, 2, 0], [2, 5, 1]]
    r = sinkhorn([.25, .75], [.2, .3, .5], c, epsilon=.7, tolerance=1e-11)
    plan = r["plan"]
    assert sum(map(sum, plan)) == pytest.approx(1)
    for j, k in combinations(range(3), 2):
        ratio = plan[0][j]*plan[1][k]/(plan[0][k]*plan[1][j])
        assert ratio == pytest.approx(exp(-(c[0][j]+c[1][k]-c[0][k]-c[1][j])/.7))


def test_fuses_drift_and_proximal_step():
    w = dict.fromkeys(("rtt_ms", "temperature_c", "watts", "quota_cu", "commit_mib"), 1)
    s = dict(w, guard=dict(accepted=True, decision="accept"))
    denied = dict(s, guard=dict(accepted=False, decision="defer"))
    assert telemetry_costs([[s, denied, {}, dict(s, watts=float("nan"))]], w) == [[5, *[float("inf")]*3]]
    assert fisher_rao([0, 1], [1, 0]) == pi
    assert fisher_rao([.2, .8], [.2, .8]) == 0
    p = proximal_step([1, 0], [[0, 1], [1, 0]], [0, 0], tau=.5, admitted=[True, True])
    assert p["distribution"][0] == pytest.approx(1/(1+exp(-1)))
    assert not proximal_step([1, 0], [[0, 1], [1, 0]], [0, 0], tau=1, admitted=[False, False])["ok"]
    with pytest.raises(ValueError):
        sinkhorn([.9], [1], [[0]])


def test_learned_products_holdout_and_in_range_violations():
    rng = Random(177)
    def sample():
        x, z = rng.uniform(3, 8), rng.random()
        return dict(rate=x, duration=24/x, noise=z)
    train, hold, test = ([sample() for _ in range(n)] for n in (96, 24, 24))
    model = discover(train, hold, ["rate", "duration", "noise"], tolerance=1e-8)
    assert any(["rate", "duration"] in r["terms"] for r in model["relations"])
    assert not inspect_frames(model, test)["alert"]
    assert inspect_frames(model, [dict(test[0], duration=test[0]["duration"]*1.01)])["alert"]
    bad_hold = [dict(f, duration=f["duration"]+.2) for f in hold]
    assert not discover(train, bad_hold, ["rate", "duration", "noise"], tolerance=1e-8)["relations"]


def test_recorder_and_spine_join_has_no_future_leakage():
    frames = [dict(ts_ms=1000*i, watts=i) for i in range(1, 25)]
    spine = [dict(ts=float(i), seq=i, files={}) for i in range(1, 25)]
    model = discover_from_exports(dict(frames=frames), spine, ["recorder.watts", "spine.seq"],
                                  train_count=16, products=False)
    assert model["relations"]
    with pytest.raises(KeyError):
        discover_from_exports(dict(frames=frames), spine[1:], ["recorder.watts", "spine.seq"],
                              train_count=16, products=False)


def test_padic_exhaustive_valuations_and_strong_triangle():
    paths = {"root": []}
    for i in range(1, 4):
        paths.update({"".join(p): list(p) for p in product("abc", repeat=i)})
    index = PadicIndex(paths)
    assert index.prime == 5
    for a, b in combinations(paths, 2):
        prefix = next((i for i, (x, y) in enumerate(zip(paths[a], paths[b])) if x != y),
                      min(len(paths[a]), len(paths[b])))
        assert prefix == index.common_depth(a, b)
        diff = abs(index.coordinates[a].padic-index.coordinates[b].padic)
        valuation = 0
        while diff % index.prime == 0:
            diff //= index.prime
            valuation += 1
        assert index.distance(a, b) == Fraction(1, index.prime**valuation)
    for a, b, c in permutations(list(paths)[:12], 3):
        assert index.distance(a, c) <= max(index.distance(a, b), index.distance(b, c))


def test_padic_root_aliases_ties_and_basin_escape():
    p = {"r": [], "same": [], "a": ["x"], "b": ["y"]}
    index = PadicIndex(p)
    assert index.distance("r", "same") == 0
    assert index.basins({"r": 3, "same": 2, "a": 0, "b": 1}, current="a", level=1)["candidate"] == "b"
    reordered = PadicIndex(dict(reversed(list(p.items()))))
    assert reordered.coordinates == index.coordinates

def test_ast_parent_map_and_calibrated_drift():
    from chimera_tp.platform.frontier.wasserstein_fluid import drift_monitor
    tree = PadicIndex.from_python("def f(x):\n    return x + 1\n")
    parent = "module/body[0]/body[0]/value"
    assert tree.common_depth(parent+"/left", parent+"/right") == 4
    processes = PadicIndex.from_parents({"init": None, "p1": "init", "p2": "init", "p3": "p1"})
    assert processes.common_depth("p1", "p3") == 2 and processes.common_depth("p2", "p3") == 1
    with pytest.raises(ValueError):
        PadicIndex.from_parents({"p1": "p2", "p2": "p1"})
    with pytest.raises(ValueError):
        PadicIndex.from_parents({"child": "absent"})
    dims = [[.5, .5]]*20
    r = drift_monitor(dims[0], dims, [[.5, .5], [.25, .75], [.5, .5]])
    assert [w["alert"] for w in r["windows"]] == [False, True, False]
    assert r["first_alert"] == 1

