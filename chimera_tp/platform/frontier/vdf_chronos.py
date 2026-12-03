"""Wesolowski proof of specified sequential work in an RSA group of unknown order."""

import hashlib
import hmac
import math
import secrets
import time
import threading

# RSA Inc., RSA-2048 challenge, decimal transcription of the published modulus.
N = int(
    "251959084756578934940271832400483985714292821262040320277"
    "771378360436620207075955562640185258807844069182906412495"
    "150821892985591491761845028084891200728449926873928072877"
    "767359714183472702618963750149718246911650776133798590957"
    "000973304597488084284017974291006424586918171951187461215"
    "151726546322822168699875491824224336372590851418654620435"
    "767984233871847744479207399342365848238242811981638150106"
    "748104516603773060562016196762561338441436038339044149526"
    "344321901146575444541784240209246165157233507787077498171"
    "257724679629263863563732899121548314381678998850404453640"
    "23527381951378636564391212010397122822120720357"
)
DOMAIN = b"CHIMERA-VDF-RSA2048-v1/"
WIDTH = 256
# A small pre-sieve skips composites before running the unchanged 24 MR witnesses.
SMALL_FACTORS = math.prod(p for p in range(3, 2000, 2) if all(p % d for d in range(3, math.isqrt(p) + 1, 2)))


def _encode(x):
    return x.to_bytes(WIDTH, "big")


def _group(seed, steps):
    if (
        not isinstance(seed, bytes)
        or not 1 <= len(seed) <= 4096
        or type(steps) is not int
        or not 1 <= steps <= 1000000
    ):
        raise ValueError("invalid VDF input")
    h = int.from_bytes(hashlib.shake_256(DOMAIN + b"base/" + seed).digest(WIDTH + 16), "big") % N
    if math.gcd(h, N) != 1 or h in (1, N - 1):
        raise ValueError("degenerate base")
    return pow(h, 2, N)


def _prime(g, y, t):
    prefix = hashlib.sha256(DOMAIN + b"prime/" + _encode(g) + _encode(y) + t.to_bytes(8, "big"))
    for i in range(8192):
        candidate = prefix.copy()
        candidate.update(i.to_bytes(2, "big"))
        raw = candidate.digest()
        n = int.from_bytes(raw[:16], "big") | (1 << 127) | 1
        if math.gcd(n, SMALL_FACTORS) != 1:
            continue
        d = n - 1
        s = (d & -d).bit_length() - 1
        d >>= s
        # Independent deterministic Fiat-Shamir-derived Miller-Rabin bases.
        witnesses = hashlib.shake_256(b"mr/" + raw).digest(16 * 24)
        from .vdf_arithmetic import probable_prime

        bases = (
            2 + int.from_bytes(witnesses[off : off + 16], "big") % (n - 3)
            for off in range(0, len(witnesses), 16)
        )
        if probable_prime(n, d, s, bases):
            return n
    raise ValueError("hash-to-prime budget")


def prove(seed, steps):
    g = _group(seed, steps)
    y = g
    for _ in range(steps):
        y = y * y % N
    # Work in the canonical quotient group Z_N*/{+1, -1} (Wesolowski/Chia):
    # uniquely represent each coset {x, N - x} by min(x, N - x) in (0, N // 2].
    y = min(y, N - y)
    ell = _prime(g, y, steps)
    pi = pow(g, (1 << steps) // ell, N)
    pi = min(pi, N - pi)
    return dict(steps=steps, y=_encode(y).hex(), pi=_encode(pi).hex(), challenge=f"{ell:032x}")


def verify(seed, steps, proof):
    try:
        g = _group(seed, steps)
        if (
            type(proof["steps"]) is not int
            or proof["steps"] != steps
            or any(not isinstance(proof[k], str) or len(proof[k]) != WIDTH * 2 for k in ("y", "pi"))
        ):
            return False
        raw_y, raw_pi = bytes.fromhex(proof["y"]), bytes.fromhex(proof["pi"])
        if len(raw_y) != WIDTH or len(raw_pi) != WIDTH:
            return False
        y, pi = int.from_bytes(raw_y, "big"), int.from_bytes(raw_pi, "big")
        half = N // 2
        if not 0 < y <= half or not 0 < pi <= half or math.gcd(y * pi, N) != 1:
            return False
        from .vdf_arithmetic import power_product

        hint = proof.get("challenge")
        if hint is None:
            ell = _prime(g, y, steps)
        else:
            if not isinstance(hint, str) or len(hint) != 32:
                return False
            raw_hint = bytes.fromhex(hint)
            if len(raw_hint) != 16:
                return False
            ell = int.from_bytes(raw_hint, "big")
            if ell.bit_length() != 128 or not ell & 1:
                return False
        # A supplied challenge can cheaply disprove the group equation. A
        # matching equation still requires independent Fiat–Shamir derivation.
        # Acceptance modulo {+1, -1} with canonical (0, N // 2] bounds prevents
        # sign-malleable dual outputs (N - y, N - pi).
        if power_product(pi, ell, g, pow(2, steps, ell), N) not in (y, N - y):
            return False
        return hint is None or ell == _prime(g, y, steps)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return False


class SoakTicket:
    """Process-local monotonic soak plus a challenge bound to one immutable policy digest."""

    def __init__(self, policy_sha256, steps, minimum_seconds, *, clock=time.monotonic):
        if not isinstance(policy_sha256, str) or len(bytes.fromhex(policy_sha256)) != 32:
            raise ValueError("expected SHA-256")
        if not math.isfinite(minimum_seconds) or minimum_seconds <= 0:
            raise ValueError("invalid soak window")
        self.seed = b"soak/" + bytes.fromhex(policy_sha256) + secrets.token_bytes(32)
        _group(self.seed, steps)
        self.policy, self.steps, self.clock = policy_sha256, steps, clock
        self.deadline = clock() + minimum_seconds

    def assess(self, policy_sha256, proof):
        eligible = (
            self.policy == policy_sha256
            and self.clock() >= self.deadline
            and verify(self.seed, self.steps, proof)
        )
        return dict(eligible=eligible, auto_activated=False)


_tickets = {}
_tickets_lock = threading.Lock()


def start_soak(policy_sha256, steps, minimum_seconds):
    if not 0 < minimum_seconds <= 7 * 86400:
        raise ValueError("soak interval must be positive and at most seven days")
    ticket = SoakTicket(policy_sha256, steps, minimum_seconds)
    with _tickets_lock:
        now = time.monotonic()
        for key in [k for k, v in _tickets.items() if v.deadline + 3600 < now]:
            del _tickets[key]
        if len(_tickets) >= 64:
            raise ValueError("soak ticket capacity reached")
        token = secrets.token_hex(16)
        _tickets[token] = ticket
    return dict(ok=True, ticket=token, policy_sha256=policy_sha256, seed_hex=ticket.seed.hex(),
                steps=steps, minimum_seconds=minimum_seconds, auto_activated=False)


def assess_soak(token, policy_sha256, proof):
    with _tickets_lock:
        ticket = _tickets.get(token)
    if ticket is None or time.monotonic() > ticket.deadline + 3600:
        return dict(ok=False, eligible=False, reason="unknown_or_expired_ticket", auto_activated=False)
    return dict(ok=True, **ticket.assess(policy_sha256, proof))


def beacon(committed_seed, epoch, steps, proof):
    seed = b"beacon/" + epoch.to_bytes(8, "big") + committed_seed
    if not verify(seed, steps, proof):
        raise ValueError("invalid beacon proof")
    return hashlib.sha256(DOMAIN + seed + bytes.fromhex(proof["y"])).hexdigest()


def seal(payload, steps):
    from ...native import chacha20_xor

    if not isinstance(payload, bytes) or len(payload) > 1048576:
        raise ValueError("invalid capsule size")
    seed = b"capsule/" + secrets.token_bytes(32)
    proof = prove(seed, steps)
    key = hashlib.sha512(DOMAIN + bytes.fromhex(proof["y"]) + seed).digest()
    nonce = secrets.token_bytes(12)
    cipher = bytes(chacha20_xor(payload, key[:32], nonce, 1))
    tag = hmac.digest(key[32:], nonce + cipher, "sha256")
    return dict(seed=seed.hex(), steps=steps, nonce=nonce.hex(), ciphertext=cipher.hex(), tag=tag.hex())


def unseal(capsule, proof):
    from ...native import chacha20_xor

    seed = bytes.fromhex(capsule["seed"])
    if not verify(seed, capsule["steps"], proof):
        raise ValueError("invalid capsule work")
    key = hashlib.sha512(DOMAIN + bytes.fromhex(proof["y"]) + seed).digest()
    nonce, cipher, tag = (bytes.fromhex(capsule[k]) for k in ("nonce", "ciphertext", "tag"))
    if not hmac.compare_digest(tag, hmac.digest(key[32:], nonce + cipher, "sha256")):
        raise ValueError("capsule integrity failure")
    return bytes(chacha20_xor(cipher, key[:32], nonce, 1))
