"""Independent numerical oracles and adversarial transport cases for Part XXXIX."""

import hashlib
import itertools
import struct
from dataclasses import replace

import pytest

np = pytest.importorskip("numpy")

from chimera_tp.platform.frontier.ouroboros import spore, sync  # noqa: E402
from chimera_tp.platform.frontier.ouroboros.attention import (  # noqa: E402
    KV, attention, partial, rotated_attention,
)
from chimera_tp.platform.frontier.ouroboros.crystal import Crystal, iterate  # noqa: E402
from chimera_tp.platform.frontier.ouroboros.policy import Plan  # noqa: E402
from chimera_tp.platform.frontier.ouroboros.spectral import (  # noqa: E402
    consolidate, decode_seed, encode_seed,
)


@pytest.fixture
def kv():
    rng = np.random.default_rng(19)
    return KV(rng.normal(size=(37, 8)), rng.normal(size=(37, 8)))


def _oracle(row, k, v):
    logits = np.array([sum(a * b for a, b in zip(row, key)) for key in k]) / len(row) ** 0.5
    return np.average(v, axis=0, weights=np.exp(logits - max(logits)))


@pytest.mark.parametrize("block", [1, 8, 13, 37, 40])
def test_rotated_independent_blocks_and_global_masses(kv, block):
    queries = kv.k[:5] * 40
    expected = [_oracle(q, kv.k, kv.v) for q in queries]
    observed = []

    def inspect(q, k, v):
        observed.append(q)
        return partial(q, k, v)

    y = rotated_attention(queries, kv, block=block, seed=55, compute=inspect)
    np.testing.assert_allclose(y, expected, atol=2e-12)
    np.testing.assert_allclose(attention(queries, kv), expected, atol=2e-12)
    assert all(not np.allclose(q, queries) for q in observed)
    assert all(not np.allclose(a, b) for a, b in itertools.combinations(observed, 2))
    with pytest.raises(ValueError):
        rotated_attention(queries, kv, compute=lambda *_: (queries, np.zeros((1, 1))))


def test_causal_mask_is_bottom_right(kv):
    q = kv.k[-5:]
    expected = [_oracle(row, kv.k[:i], kv.v[:i]) for i, row in enumerate(q, 33)]
    np.testing.assert_allclose(attention(q, kv, causal=True), expected, atol=1e-12)


def test_crystal_no_future_reads_or_cache_growth(kv):
    model = Crystal(8, layers=4)
    plan = Plan("test", 0.3, 8, 3)
    y, info = model.run(kv.k, plan, atol=0)
    x = kv.k.copy()
    x[26:] *= -10
    other, _ = model.run(x, plan, atol=0)
    np.testing.assert_array_equal(y.k[:26], other.k[:26])
    assert not np.allclose(y.k[26:], other.k[26:])
    assert info["layer_calls"] == 5 * 4 * 3
    assert info["retained_kv_bytes"] == 2 * (37 + 3 * 5) * 8 * 8
    assert info["standard_kv_bytes"] == 4 * kv.nbytes
    _, protected = model.run(kv.k, replace(plan, alpha=1))
    assert protected["retained_kv_bytes"] == kv.nbytes
    a, _ = model.run(kv.k, replace(plan, alpha=0))
    b, _ = model.run(kv.k, replace(plan, alpha=0, passes=1))
    assert a.residual(b) == 0


def test_stop_checks_v_and_distinguishes_cap_deadline_convergence(kv):
    plan = Plan("test", 0.2, 8, 5)

    def moving(old):
        return (kv if old is None else KV(old.k, old.v + 1)), ()

    result = iterate(moving, plan)
    assert result.stop == "limit"
    np.testing.assert_allclose(result.residuals, [kv.k.size ** 0.5] * 4)
    assert iterate(moving, plan, budget_ms=0).stop == "deadline"
    assert iterate(lambda _: (kv, ()), plan).stop == "converged"
    for invalid in (float("nan"), -1, float("inf")):
        with pytest.raises(ValueError):
            iterate(moving, plan, atol=invalid)
    with pytest.raises(ValueError):
        KV(kv.k, kv.v * np.nan)


def test_weighted_merge_binds_layout_and_test_evidence(kv):
    a = sync.Branch(kv, "m", "prefix1", 8, 0)
    b = replace(a, pair=KV(-kv.k, -kv.v), passed=0, failed=8)
    result, weights = sync.merge([a, b])
    np.testing.assert_allclose(weights, [0.9, 0.1])
    np.testing.assert_allclose(result.v, 0.8 * kv.v)
    np.testing.assert_allclose(result.k, 0.8 * kv.k)
    for wrong in (replace(b, model="m2"), replace(b, alignment="prefix2"), replace(b, failed=0),
                  replace(b, failed=-1), replace(b, pair=KV(kv.k[:-1], kv.v[:-1]))):
        with pytest.raises(ValueError):
            sync.merge([a, wrong])


@pytest.mark.parametrize("dtype", ["f4", "f8"])
def test_multistripe_sparse_and_dense_delta(dtype):
    rng = np.random.default_rng(42)
    k = rng.normal(size=(2049, 16)).astype(dtype)
    raw = sync.pack_kv(KV(k, -k))
    old = bytearray(raw)
    for index in (0, 257, 64000, 64256, len(raw) - 1):
        old[index] ^= 23
    packet = sync.encode(raw)
    recovered = sync.decode(bytes(old), packet)
    assert recovered == raw
    np.testing.assert_array_equal(sync.unpack_kv(recovered).k, k)
    assert sync.decode(raw, packet) == raw
    with pytest.raises(sync.FullStateRequired):
        sync.decode(bytes(len(raw)), packet)


def test_every_packet_byte_checked_and_stripe_header_bounded():
    packet = sync.encode(b"abc", errors=1)
    for pos in range(len(packet)):
        damaged = bytearray(packet)
        damaged[pos] ^= 1
        with pytest.raises(sync.FullStateRequired):
            sync.decode(b"abc", bytes(damaged))
    body = bytearray(packet[:-32])
    struct.pack_into("!I", body, sync._PREFIX.size + 32 + 12, 2**32 - 1)
    with pytest.raises(sync.FullStateRequired, match="stripe"):
        sync.decode(b"abc", bytes(body) + hashlib.sha256(body).digest())
    with pytest.raises(ValueError):
        sync.unpack_kv(b"abc")


def test_ppm_fallback_round_trips_and_matches_native_frame(monkeypatch):
    from chimera_tp import native

    # Native Rust and C encoders emit a truncated 32-bit low register on shift.
    sample = b"CHIMERA-TP"
    expected = bytes.fromhex("0a00000000bcb78566fb0cda5dcb921f95a0")
    corpus = (b"", sample, sample * 30, bytes(range(256)) * 5, b"\xff" * 1200,
              np.random.default_rng(39).bytes(12789))
    encoded = [native.ppm_compress(data) for data in corpus]
    assert encoded[1] == expected
    monkeypatch.setattr(native, "_DLL", None)
    for data, frame in zip(corpus, encoded):
        assert native.ppm_compress(data) == frame
        assert native.ppm_decompress(frame) == data


def test_spectral_error_loss_reporting_and_limits(kv):
    plan = Plan("consolidate", 0.4, 4096, 1, True)
    seed, stats = consolidate([kv, kv], plan, rank=4, stride=3)
    reconstructed = decode_seed(seed)
    assert reconstructed.k.shape == (74, 8)
    assert decode_seed(seed, expand=False).v.shape == (25, 8)
    assert 0 < stats["relative_l2"] < 1
    assert stats["quantization_loss_after"] <= stats["quantization_loss_before"]
    with pytest.raises(ValueError):
        consolidate([kv], replace(plan, consolidate=False), rank=4, stride=3)
    for rank in (0, 3, 32):
        with pytest.raises(ValueError):
            encode_seed(kv, rank=rank)
    with pytest.raises(ValueError):
        decode_seed(seed[:-1])
    body = struct.pack("<4sIIIII", b"OSE1", 8, 4, 1, 2, 1) + bytes([255]) * 4
    with pytest.raises(ValueError, match="compressed length"):
        decode_seed(body + hashlib.sha256(body).digest())


def test_fountain_all_thirds_lost_and_bad_mix(kv):
    seed, _ = encode_seed(kv, rank=8)
    frames = list(spore.frames(seed))
    assert len(frames) >= 12
    for kept in itertools.combinations(range(6), 4):
        subset = [f for i, f in enumerate(frames) if i % 6 in kept]
        assert spore.recover(reversed(subset + subset[:1])) == seed
    assert spore.recover(spore.pcm_loopback(f) for f in frames) == seed
    assert spore.recover(spore.from_qr(spore.qr_text(f)) for f in frames) == seed
    with pytest.raises(ValueError):
        spore.recover([frames[0]] * 6)
    with pytest.raises(ValueError):
        spore.recover([frames[0][:-1], *frames[3:]])
    with pytest.raises(ValueError, match="mixed"):
        spore.recover([*frames, next(spore.frames(b"other"))])


def test_real_qr_loopback():
    pytest.importorskip("qrcode")
    pytest.importorskip("PIL")
    cv2 = pytest.importorskip("cv2")
    rng = np.random.default_rng(39)
    rng.standard_normal((96, 16), dtype=np.float32)  # Match the Lab input stream.
    t = np.arange(131072, dtype=np.float32)[:, None] / np.array([250, 500, 1250, 2000], dtype=np.float32)
    smooth = np.concatenate([np.sin(t), np.cos(t)], axis=1) @ rng.standard_normal((8, 32), dtype=np.float32)
    seed, _ = encode_seed(KV(smooth[:, :16], smooth[:, 16:]), rank=8, stride=128, rounds=4)
    detector = cv2.QRCodeDetector()
    kept = []
    for index, packet in enumerate(spore.frames(seed)):
        text, _, _ = detector.detectAndDecode(spore.verified_qr(packet))
        assert spore.from_qr(text) == packet
        if index % 6 not in (0, 4):
            kept.append(spore.from_qr(text))
    assert spore.recover(kept) == seed
