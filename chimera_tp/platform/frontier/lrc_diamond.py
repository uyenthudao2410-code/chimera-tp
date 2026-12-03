"""Tamo–Barg code over GF(256), locality two on multiplicative cosets of size three."""

import hashlib
from itertools import combinations, product
from math import comb
from typing import Any, Callable
from zlib import crc32

EXP, LOG = [0] * 510, [0] * 256
v = 1
for i in range(255):
    EXP[i], LOG[v] = v, i
    v <<= 1
    if v & 256:
        v ^= 0x11D
EXP[255:] = EXP[:255]


def mul(a, b):
    return EXP[LOG[a] + LOG[b]] if a and b else 0


def power(a, k):
    return 1 if k == 0 else EXP[(LOG[a] * k) % 255] if a else 0


def inv(x):
    if not x:
        raise ValueError("zero has no inverse")
    return EXP[255 - LOG[x]]


def _eval(poly, x):
    val = 0
    for c in reversed(poly):
        val = mul(val, x) ^ c
    return val


def _solve(a, n):
    row, pivots = 0, []
    for j in range(n):
        p = next((i for i in range(row, len(a)) if a[i][j]), None)
        if p is None:
            continue
        a[row], a[p] = a[p], a[row]
        a[row] = [mul(x, inv(a[row][j])) for x in a[row]]
        for i in range(len(a)):
            if i != row and a[i][j]:
                f = a[i][j]
                a[i] = [x ^ mul(f, y) for x, y in zip(a[i], a[row])]
        pivots.append(j)
        row += 1
    if any(r[-1] for r in a[row:]):
        return None
    result = [0] * n
    for i, j in enumerate(pivots):
        result[j] = a[i][-1]
    return result


def _divide(q, e):
    a = list(q)
    out = [0] * (len(q) - len(e) + 1)
    for i in reversed(range(len(out))):
        out[i] = a[i + len(e) - 1]
        for j, x in enumerate(e):
            a[i + j] ^= mul(out[i], x)
    return out if not any(a) else None


def unique_polynomial(points, word, degree, erased, radius):
    """Berlekamp–Welch on the received evaluations with known erasures."""
    qn = degree + radius + 1
    rows = []
    for i, (x, y) in enumerate(zip(points, word)):
        if i in erased:
            continue
        basis = [power(x, j) for j in range(qn)]
        rows.append(basis + [mul(y, p) for p in basis[:radius]] + [mul(y, power(x, radius))])
    if len(rows) < qn + radius:
        return None
    solution = _solve(rows, qn + radius)
    if solution is None:
        return None
    poly = _divide(solution[:qn], solution[qn:] + [1])
    if (
        poly is None
        or sum(_eval(poly, x) != y for i, (x, y) in enumerate(zip(points, word)) if i not in erased) > radius
    ):
        return None
    return poly


class Diamond:
    def __init__(self, groups=6, k=8):
        if (
            type(groups) is not int
            or type(k) is not int
            or not 3 <= groups <= 32
            or k % 2
            or not 2 <= k < 2 * groups
        ):
            raise ValueError("expected 3..32 triples and positive even dimension below 2*groups")
        self.n, self.k = 3 * groups, k
        self.exponents = [3 * (i // 2) + i % 2 for i in range(k)]
        self.degree = self.exponents[-1]
        self.distance = self.n - self.degree
        self.points = [EXP[j + 85 * t] for j in range(groups) for t in range(3)]

    def encode(self, data):
        if not isinstance(data, bytes) or len(data) != self.k:
            raise ValueError("one stripe contains k bytes")
        dense = [0] * (self.degree + 1)
        for j, c in zip(self.exponents, data):
            dense[j] = c
        return bytes(_eval(dense, x) for x in self.points)

    def repair(self, index, read):
        if type(index) is not int or not 0 <= index < self.n:
            raise ValueError("invalid shard")
        i, j = [p for p in range(index // 3 * 3, index // 3 * 3 + 3) if p != index]
        a, b, x = self.points[i], self.points[j], self.points[index]
        u, v = read(i), read(j)
        return u ^ mul(mul(u ^ v, inv(a ^ b)), x ^ a)

    def recover(self, available):
        if len(available) < self.n - self.distance + 1:
            raise ValueError("insufficient shards for guaranteed recovery")
        rows = []
        for i, y in available.items():
            if type(i) is not int or not 0 <= i < self.n or type(y) is not int or not 0 <= y < 256:
                raise ValueError("invalid shard")
            rows.append([power(self.points[i], e) for e in self.exponents] + [y])
        data = _solve(rows, self.k)
        if data is None:
            raise ValueError("inconsistent survivors")
        return bytes(data)

    def _bw(self, word, erased, radius):
        poly = unique_polynomial(self.points, word, self.degree, erased, radius)
        if poly is None or any(poly[j] for j in range(len(poly)) if j not in self.exponents):
            return None
        return bytes(poly[j] for j in self.exponents)

    def list_decode(self, word, errors, expected_crc, *, max_trials=512):
        """Cover bounded erasure patterns, then uniquely decode each punctured RS parent."""
        if (
            not isinstance(word, bytes)
            or len(word) != self.n
            or type(errors) is not int
            or not 0 <= errors < self.distance
        ):
            raise ValueError("invalid received word or error bound")
        erase = max(0, 2 * errors - self.distance + 1)
        if type(max_trials) is not int or not 1 <= max_trials <= 4096:
            raise ValueError("expected a trial budget in [1, 4096]")
        # A triple whose local parity fails must contain at least one error.
        # Guess one position per disjoint failing triple, then complete the
        # erasure pattern. Every codeword in radius has a covered hypothesis.
        bad = [
            tuple(range(i, i + 3)) for i in range(0, self.n, 3) if self.repair(i, word.__getitem__) != word[i]
        ]
        if len(bad) > errors:
            return dict(ok=False, reason="outside_radius", candidates=0, matching=0, trials=0)
        forced = bad[:erase]
        count = comb(self.n, erase)
        guided_count = 3 ** len(forced) * comb(self.n - len(forced), erase - len(forced))
        if count <= guided_count:
            forced = []
        else:
            count = guided_count
        if count > max_trials:
            return dict(ok=False, reason="enumeration_budget", required_trials=count)

        def hypotheses():
            for prefix in product(*forced):
                remaining = [i for i in range(self.n) if i not in prefix]
                for extra in combinations(remaining, erase - len(prefix)):
                    yield prefix + extra

        candidates = set()
        for indices in hypotheses():
            data = self._bw(word, set(indices), errors - erase)
            if data is not None and sum(x != y for x, y in zip(self.encode(data), word)) <= errors:
                candidates.add(data)
        matching = [d for d in candidates if crc32(d) == expected_crc]
        return dict(
            ok=len(matching) == 1,
            data_hex=matching[0].hex() if len(matching) == 1 else None,
            candidates=len(candidates),
            matching=len(matching),
            trials=count,
        )


MAX_PAYLOAD_BYTES = 4 * 1024 * 1024
_XOR_CHUNK = 32768
_MUL_TABLES: tuple[bytes, ...] | None = None


def _get_mul_tables() -> tuple[bytes, ...]:
    global _MUL_TABLES
    if _MUL_TABLES is None:
        tables = [bytes(256)]
        for a in range(1, 256):
            log_a = LOG[a]
            row = bytearray(256)
            for x in range(1, 256):
                row[x] = EXP[log_a + LOG[x]]
            tables.append(bytes(row))
        _MUL_TABLES = tuple(tables)
    return _MUL_TABLES


def _linear_combine_bytes(
    coeffs: tuple[int, ...] | list[int],
    blobs: list[bytes],
    tables: tuple[bytes, ...],
) -> bytes:
    if not blobs:
        return b""
    length = len(blobs[0])
    if length == 0:
        return b""
    active = [(c, b) for c, b in zip(coeffs, blobs) if c]
    if not active:
        return bytes(length)
    if len(active) == 1:
        c, b = active[0]
        return b if c == 1 else b.translate(tables[c])
    if length <= _XOR_CHUNK:
        acc = 0
        for c, b in active:
            term = b if c == 1 else b.translate(tables[c])
            acc ^= int.from_bytes(term, "little")
        return acc.to_bytes(length, "little")
    out = bytearray(length)
    for start in range(0, length, _XOR_CHUNK):
        end = min(length, start + _XOR_CHUNK)
        chunk_len = end - start
        acc = 0
        for c, b in active:
            sl = b[start:end]
            term = sl if c == 1 else sl.translate(tables[c])
            acc ^= int.from_bytes(term, "little")
        out[start:end] = acc.to_bytes(chunk_len, "little")
    return bytes(out)


class StripedDiamond(Diamond):
    """Arbitrary-size striped Tamo-Barg LRC payload codec with SHA-256 verification."""

    MAX_PAYLOAD_BYTES = MAX_PAYLOAD_BYTES

    def __init__(self, groups: int = 6, k: int = 8) -> None:
        super().__init__(groups=groups, k=k)
        self.groups = groups
        self.r = 2
        self._tables = _get_mul_tables()
        self._gen: tuple[tuple[int, ...], ...] = tuple(
            tuple(power(x, e) for e in self.exponents) for x in self.points
        )
        plans: list[tuple[int, int, int, int]] = []
        for idx in range(self.n):
            base = (idx // 3) * 3
            i, j = [p for p in range(base, base + 3) if p != idx]
            a, b, x = self.points[i], self.points[j], self.points[idx]
            inv_ab = inv(a ^ b)
            c_b = mul(x ^ a, inv_ab)
            c_a = 1 ^ c_b
            plans.append((i, j, c_a, c_b))
        self._repair_plan: tuple[tuple[int, int, int, int], ...] = tuple(plans)

    def encode_payload(self, data: bytes) -> dict[str, Any]:
        if not isinstance(data, bytes):
            raise ValueError("payload must be bytes")
        original_len = len(data)
        if original_len > self.MAX_PAYLOAD_BYTES:
            raise ValueError("payload exceeds 4 MiB limit")
        payload_sha256 = hashlib.sha256(data).hexdigest()
        if original_len == 0:
            return {
                "shards": [b""] * self.n,
                "original_len": 0,
                "stripes": 0,
                "k": self.k,
                "n": self.n,
                "groups": self.groups,
                "r": self.r,
                "distance": self.distance,
                "min_shards": self.n - self.distance + 1,
                "payload_sha256": payload_sha256,
                "shard_sha256s": [payload_sha256] * self.n,
            }
        k = self.k
        stripes = (original_len + k - 1) // k
        pad_len = stripes * k - original_len
        padded = data if pad_len == 0 else data + bytes(pad_len)
        cols = [padded[c::k] for c in range(k)]
        tables = self._tables
        shards = [_linear_combine_bytes(row, cols, tables) for row in self._gen]
        shard_sha256s = [hashlib.sha256(s).hexdigest() for s in shards]
        return {
            "shards": shards,
            "original_len": original_len,
            "stripes": stripes,
            "k": self.k,
            "n": self.n,
            "groups": self.groups,
            "r": self.r,
            "distance": self.distance,
            "min_shards": self.n - self.distance + 1,
            "payload_sha256": payload_sha256,
            "shard_sha256s": shard_sha256s,
        }

    def repair_payload_shard(self, index: int, read_shard: Callable[[int], bytes]) -> bytes:
        if type(index) is not int or not 0 <= index < self.n:
            raise ValueError("invalid shard")
        if not callable(read_shard):
            raise ValueError("read_shard must be callable")
        i, j, c_a, c_b = self._repair_plan[index]
        s_a = read_shard(i)
        s_b = read_shard(j)
        if not isinstance(s_a, bytes) or not isinstance(s_b, bytes):
            raise ValueError("shard must be bytes")
        if len(s_a) != len(s_b):
            raise ValueError("shard length mismatch")
        if len(s_a) > (self.MAX_PAYLOAD_BYTES + self.k - 1) // self.k:
            raise ValueError("shard exceeds payload limit")
        if not s_a:
            return b""
        return _linear_combine_bytes((c_a, c_b), [s_a, s_b], self._tables)

    def recover_payload(
        self,
        available: dict[int, bytes],
        *,
        original_len: int,
        payload_sha256: str,
    ) -> bytes:
        if type(original_len) is not int or not 0 <= original_len <= self.MAX_PAYLOAD_BYTES:
            raise ValueError("invalid original_len")
        if not isinstance(payload_sha256, str):
            raise ValueError("payload_sha256_mismatch")
        if not isinstance(available, dict) or len(available) < self.n - self.distance + 1:
            raise ValueError("insufficient shards for guaranteed recovery")
        expected_stripes = (original_len + self.k - 1) // self.k
        for idx, blob in available.items():
            if type(idx) is not int or not 0 <= idx < self.n or not isinstance(blob, bytes):
                raise ValueError("invalid shard")
            if len(blob) != expected_stripes:
                raise ValueError("shard length mismatch")

        expected_digest = payload_sha256.lower()
        if original_len == 0:
            if hashlib.sha256(b"").hexdigest() != expected_digest:
                raise ValueError("payload_sha256_mismatch")
            return b""

        avail_indices = sorted(available)
        piv_indices: list[int] = []
        basis: list[tuple[int, list[int]]] = []
        for s in avail_indices:
            vec = list(self._gen[s])
            for pcol, brow in basis:
                fac = vec[pcol]
                if fac:
                    vec = [x ^ mul(fac, y) for x, y in zip(vec, brow)]
            pcol = next((col for col in range(self.k) if vec[col]), None)
            if pcol is not None:
                inv_p = inv(vec[pcol])
                vec = [mul(x, inv_p) for x in vec]
                basis.append((pcol, vec))
                piv_indices.append(s)
                if len(piv_indices) == self.k:
                    break
        if len(piv_indices) < self.k:
            raise ValueError("insufficient independent shards for recovery")

        k = self.k
        aug = [
            list(self._gen[s]) + [1 if r == c else 0 for c in range(k)]
            for r, s in enumerate(piv_indices)
        ]
        for col in range(k):
            piv = next((r for r in range(col, k) if aug[r][col]), None)
            if piv is None:
                raise ValueError("singular recovery matrix")
            if piv != col:
                aug[col], aug[piv] = aug[piv], aug[col]
            inv_p = inv(aug[col][col])
            aug[col] = [mul(x, inv_p) for x in aug[col]]
            for r in range(k):
                if r != col and aug[r][col]:
                    fac = aug[r][col]
                    aug[r] = [x ^ mul(fac, y) for x, y in zip(aug[r], aug[col])]
        inv_mat = [row[k:] for row in aug]

        tables = self._tables
        piv_shards = [available[s] for s in piv_indices]
        cols = [_linear_combine_bytes(inv_mat[c], piv_shards, tables) for c in range(k)]

        raw = bytearray(expected_stripes * k)
        for c, col_bytes in enumerate(cols):
            raw[c::k] = col_bytes
        out = bytes(raw[:original_len])

        if hashlib.sha256(out).hexdigest() != expected_digest:
            raise ValueError("payload_sha256_mismatch")
        if any(raw[original_len:]):
            raise ValueError("inconsistent_survivors")
        piv_set = set(piv_indices)
        for s in avail_indices:
            if s not in piv_set and _linear_combine_bytes(self._gen[s], cols, tables) != available[s]:
                raise ValueError("inconsistent_survivors")
        return out
