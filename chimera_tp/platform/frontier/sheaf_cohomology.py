"""Scalar cellular sheaves over Q on a finite oriented graph, optionally with 2-cells."""

from __future__ import annotations

from collections import deque
from fractions import Fraction
from math import isfinite


def _integer(value):
    if type(value) is not int or abs(value) > 10**6:
        raise ValueError("expected an integer coefficient with magnitude <= 1000000")
    return value


def _reduce(rows, width):
    """Reduced echelon form and pivot columns of the first width columns."""
    a = [[Fraction(v) for v in row] for row in rows]
    pivots = []
    for col in range(width):
        i = len(pivots)
        j = next((j for j in range(i, len(a)) if a[j][col]), None)
        if j is None:
            continue
        a[i], a[j] = a[j], a[i]
        p = a[i][col]
        a[i] = [v / p for v in a[i]]
        for j, row in enumerate(a):
            if j != i and row[col]:
                factor = row[col]
                a[j] = [v - factor * u for v, u in zip(row, a[i])]
        pivots.append(col)
    return a, pivots


def _homogeneous_basis(reduced, pivots, n):
    basis = []
    for free in sorted(set(range(n)) - set(pivots)):
        v = [Fraction(0)] * n
        v[free] = Fraction(1)
        for row, pivot in zip(reduced, pivots):
            v[pivot] = -row[free]
        basis.append([str(x) for x in v])
    return basis


class GraphSheaf:
    """An edge imposes head_map*x[head] - tail_map*x[tail] = offset."""

    def __init__(self, nodes, edges, faces=()):
        if not 1 <= len(nodes) <= 32 or len(edges) > 48 or len(faces) > 32:
            raise ValueError("sheaf bound is 32 vertices, 48 edges and 32 faces")
        if any(not isinstance(n, str) or not n for n in nodes) or len(set(nodes)) != len(nodes):
            raise ValueError("expected unique nonempty vertex names")
        self.nodes = list(nodes)
        self.ids = []
        self.delta = []
        self.offsets = []
        for edge in edges:
            name = edge["id"]
            if not isinstance(name, str) or not name or name in self.ids:
                raise ValueError("expected unique nonempty edge ids")
            row = [0] * len(nodes)
            row[self.nodes.index(edge["tail"])] -= _integer(edge.get("tail_map", 1))
            row[self.nodes.index(edge["head"])] += _integer(edge.get("head_map", 1))
            self.ids.append(name)
            self.delta.append(row)
            self.offsets.append(_integer(edge.get("offset", 0)))
        self.faces = []
        for face in faces:
            row = [0] * len(edges)
            for name, coeff in face.items():
                row[self.ids.index(name)] = _integer(coeff)
            if any(sum(c * d for c, d in zip(row, col)) for col in zip(*self.delta)):
                raise ValueError("invalid face restrictions: delta1 * delta0 must vanish")
            self.faces.append(row)

    def _solve(self, kept):
        n = len(self.nodes)
        augmented = [self.delta[i] + [self.offsets[i]] +
                     [int(i == j) for j in kept] for i in kept]
        reduced, pivots = _reduce(augmented, n)
        obstruction = next((row for row in reduced[len(pivots):] if row[n]), None)
        return reduced, pivots, obstruction

    def analyze(self, *, cut_budget=128):
        if type(cut_budget) is not int or not 1 <= cut_budget <= 1024:
            raise ValueError("expected 1..1024 cut search states")
        n = len(self.nodes)
        all_edges = tuple(range(len(self.ids)))
        rows, pivots, obstruction = self._solve(all_edges)
        _, face_pivots = _reduce(self.faces, len(all_edges))
        cocycle = all(sum(c * b for c, b in zip(face, self.offsets)) == 0 for face in self.faces)
        columns = list(zip(*self.delta)) if self.delta else [()] * n
        laplacian = [[sum(x*y for x, y in zip(c, d)) for d in columns] for c in columns]
        result = dict(
            ok=True, consistent=obstruction is None, h0_dimension=n-len(pivots),
            h1_dimension=len(all_edges)-len(pivots)-len(face_pivots),
            h0_basis=_homogeneous_basis(rows, pivots, n), laplacian=laplacian,
            offset_is_cocycle=cocycle, nonzero_obstruction_class=cocycle and obstruction is not None,
            section=None, witness=None, minimum_cut=[], cut_search_complete=True,
        )
        if obstruction is None:
            section = [Fraction(0)] * n
            for row, pivot in zip(rows, pivots):
                section[pivot] = row[n]
            result["section"] = dict(zip(self.nodes, map(str, section)))
            return result

        # The left-null witness proves y*delta=0 and y*b != 0. Every repair
        # must hit its support. Breadth-first search thus certifies cardinality.
        def support(row, kept):
            return [i for i, val in zip(kept, row[n+1:]) if val]

        result["witness"] = {
            "edge_weights": {self.ids[i]: str(v) for i, v in enumerate(obstruction[n+1:]) if v},
            "offset_pairing": str(obstruction[n]),
        }
        queue = deque([frozenset([i]) for i in support(obstruction, all_edges)])
        seen = set(queue)
        for _ in range(cut_budget):
            if not queue:
                break
            cut = queue.popleft()
            kept = [i for i in all_edges if i not in cut]
            _, _, conflict = self._solve(kept)
            if conflict is None:
                result["minimum_cut"] = [self.ids[i] for i in sorted(cut)]
                return result
            for i in support(conflict, kept):
                child = cut | {i}
                if child not in seen:
                    seen.add(child)
                    queue.append(child)
        result.update(minimum_cut=None, cut_search_complete=False)
        return result

    def diffuse(self, values, *, steps=16):
        """Synchronous local messages implementing gradient descent on ||delta*x-b||²/2."""
        if set(values) != set(self.nodes) or type(steps) is not int or not 0 <= steps <= 2048:
            raise ValueError("provide all vertex values and 0..2048 steps")
        x = [float(values[node]) for node in self.nodes]
        if not all(isfinite(v) for v in x):
            raise ValueError("non-finite vertex value")
        sparse = [[(i, a) for i, a in enumerate(row) if a] for row in self.delta]
        upper = [0] * len(x)
        for edge in sparse:
            norm = sum(abs(a) for _, a in edge)
            for i, a in edge:
                upper[i] += abs(a) * norm
        step_size = 1 / max(1, max(upper))
        for k in range(steps + 1):
            grad = [0.0] * len(x)
            residuals = []
            for edge, b in zip(sparse, self.offsets):
                residual = sum(a*x[i] for i, a in edge) - b
                residuals.append(residual)
                for i, a in edge:
                    grad[i] += a * residual
            if k < steps:
                x = [v-step_size*g for v, g in zip(x, grad)]
        return dict(ok=True, values=dict(zip(self.nodes, x)), steps=steps,
                    residual_linf=max(map(abs, residuals), default=0.0), step_size=step_size)
