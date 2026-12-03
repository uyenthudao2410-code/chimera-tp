"""Lossless prefix-tree geometry with a packed LCA index and exact Q_p coordinates."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from math import isfinite, isqrt


@dataclass(frozen=True, slots=True)
class Coordinate:
    packed: int
    padic: int
    depth: int


def _next_prime(n):
    n = max(n, 2)
    while any(n % i == 0 for i in range(2, isqrt(n)+1)):
        n += 1
    return n


class PadicIndex:
    """Immutable vocabulary per construction. Digits 1..p-1 leave zero for termination."""

    def __init__(self, paths):
        if not 1 <= len(paths) <= 4096:
            raise ValueError("expected 1..4096 objects")
        children = [{}]
        ends = {}
        for key, path in paths.items():
            if not isinstance(key, str) or not isinstance(path, (list, tuple)) or len(path) > 128:
                raise ValueError("expected named paths of at most 128 labels")
            node = 0
            for label in path:
                if not isinstance(label, str) or not label:
                    raise ValueError("expected nonempty path labels")
                if label not in children[node]:
                    if len(children) >= 16384:
                        raise ValueError("prefix tree exceeds 16384 vertices")
                    children[node][label] = len(children)
                    children.append({})
                node = children[node][label]
            ends[key] = node
        branching = max(map(len, children))
        self.prime = _next_prime(branching + 1)
        self.width = max(1, branching.bit_length())
        coordinates = [Coordinate(0, 0, 0)] * len(children)
        powers = [self.prime**i for i in range(max(map(len, paths.values()))+1)]
        for i, entries in enumerate(children):
            c = coordinates[i]
            for digit, label in enumerate(sorted(entries), 1):
                packed = c.packed | (digit << (c.depth*self.width))
                coord = c.padic + digit*powers[c.depth]
                coordinates[entries[label]] = Coordinate(packed, coord, c.depth+1)
        self.coordinates = {name: coordinates[node] for name, node in ends.items()}

    @classmethod
    def from_parents(cls, parents):
        """Index a process hierarchy or chosen call tree. Roots have a null parent."""
        if not 1 <= len(parents) <= 4096:
            raise ValueError("expected 1..4096 nodes")
        paths = {}
        for name in parents:
            pending = []
            seen = set()
            node = name
            while node is not None and node not in paths:
                if node in seen or node not in parents or len(pending) >= 128:
                    raise ValueError("hierarchy has a cycle, missing parent or excessive depth")
                seen.add(node)
                pending.append(node)
                node = parents[node]
            path = paths.get(node, [])
            for child in reversed(pending):
                path = [*path, child]
                paths[child] = path
        return cls(paths)

    @classmethod
    def from_python(cls, source):
        """Index field paths of a Python AST. The supplied source is parsed as data."""
        import ast
        if not isinstance(source, str) or len(source.encode("utf-8")) > 65536:
            raise ValueError("Python source exceeds 64 KiB")
        try:
            root = ast.parse(source)
        except (SyntaxError, RecursionError) as exc:
            raise ValueError("invalid or excessively nested Python AST") from exc
        paths = {}
        stack = [(root, "module", ["module"])]
        while stack:
            node, name, path = stack.pop()
            if len(paths) >= 4096 or len(path) > 128:
                raise ValueError("AST exceeds the index bounds")
            paths[name] = path
            for field, value in ast.iter_fields(node):
                children = enumerate(value) if isinstance(value, list) else [(None, value)]
                for i, child in children:
                    if isinstance(child, ast.AST):
                        label = field if i is None else f"{field}[{i}]"
                        stack.append((child, name+"/"+label, path+[label]))
        return cls(paths)

    def common_depth(self, first, second):
        a, b = self.coordinates[first], self.coordinates[second]
        diff = a.packed ^ b.packed
        return ((diff & -diff).bit_length()-1)//self.width if diff else a.depth

    def distance(self, first, second):
        if self.coordinates[first] == self.coordinates[second]:
            return Fraction(0)
        return Fraction(1, self.prime**self.common_depth(first, second))

    def describe_pair(self, first, second):
        def describe(c):
            return dict(packed_hex=hex(c.packed), p_adic_hex=hex(c.padic), depth=c.depth,
                        packed_bytes=(c.packed.bit_length()+7)//8)

        return dict(ok=True, prime=self.prime, bits_per_level=self.width,
                    first=describe(self.coordinates[first]), second=describe(self.coordinates[second]),
                    common_depth=self.common_depth(first, second), distance=str(self.distance(first, second)))

    def basins(self, energies, *, current, level):
        """Lowest observed energy per prefix ball and best member outside the current ball."""
        if type(level) is not int or not 1 <= level <= 128 or set(energies) != set(self.coordinates):
            raise ValueError("expected an energy for every object and a cut level in 1..128")
        if not all(type(v) in (int, float) and isfinite(v) for v in energies.values()):
            raise ValueError("energies must be finite")
        mask = (1 << (self.width*level)) - 1
        minima = {}
        for name, value in energies.items():
            ball = self.coordinates[name].packed & mask
            if ball not in minima or (value, name) < minima[ball]:
                minima[ball] = (value, name)
        here = self.coordinates[current].packed & mask
        other = min((v for k, v in minima.items() if k != here), default=None)
        return dict(ok=True, basins=len(minima), minima={hex(k): v[1] for k, v in minima.items()},
                    candidate=other[1] if other else None, auto_activated=False)
