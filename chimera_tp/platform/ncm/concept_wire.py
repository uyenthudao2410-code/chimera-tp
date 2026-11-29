"""Wave 2B (#2): CHIMERA-CONCEPT-WIRE (`PH-NCM` x `UEP-RLNC`) — Progressive Wire Protocol (Organ 1).

Applies Next-Concept Modeling's Nested-Dropout hierarchy to network transport over
``PHANTOM-5MS`` / ``GF(256)`` (reusing ``chimera_tp.gf256``):

    Layer 0 (L0_CONCEPT,  <= 64 B, 3x FEC redundancy):
        Carries 6-byte VSA-RVQ code + 32-byte compact semantic gist + SHA-256 prefix.
        Even under 30%-50% UDP packet loss, ANY single surviving L0 packet decodes the
        actionable meaning in 1 RTT (~5.3 ms), letting Friston/Precog/Spore PWA react
        immediately BEFORE the rest of the payload arrives.
    Layer 1 (L1_STRUCTURE, 1.5x GF(256) FEC):
        Carries compressed structural skeleton / salient headers so receivers get full
        structural clarity early.
    Layer 2 (L2_LOSSLESS_RESIDUAL, GF(256) RLNC + zlib exact bytes):
        Carries exact source + linear-combination repair shards over GF(256). Once any
        K linearly independent L2 packets arrive, Gaussian elimination over GF(256)
        recovers the **100% bit-exact original payload verified by full SHA-256**.

Strictly obeys Law 3 (tiny packets protecting svhome 15W) and Law 7 (100% stdlib).
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import struct
import time
import zlib
from dataclasses import dataclass
from typing import Any, Iterable

from ...gf256 import crc16_ccitt, gf_inv, gf_mul, scale_bytes, xor_bytes
from .vsa_rvq import RVQ_CODE_BYTES, VsaResidualQuantizer

CONCEPT_WIRE_MAGIC = b"PHNC"
# Header: magic(4s) ver(B) layer(B) stream_id(I) pkt_idx(H) k_req(H) orig_len(I) crc16(H) = 20 B
_HDR_STRUCT = struct.Struct("<4sBBIHHIH")
_HDR_LEN = _HDR_STRUCT.size

LAYER_L0_CONCEPT = 0
LAYER_L1_STRUCTURE = 1
LAYER_L2_RESIDUAL = 2


@dataclass(frozen=True)
class ConceptWirePacket:
    """Single self-describing PH-NCM wire datagram."""

    layer: int
    stream_id: int
    pkt_idx: int
    k_required: int
    orig_len: int
    raw_bytes: bytes

    def size(self) -> int:
        return len(self.raw_bytes)


def _pack_datagram(layer: int, stream_id: int, pkt_idx: int, k_req: int, orig_len: int, body: bytes) -> bytes:
    crc = crc16_ccitt(body)
    hdr = _HDR_STRUCT.pack(CONCEPT_WIRE_MAGIC, 1, layer, stream_id & 0xFFFFFFFF, pkt_idx, k_req, orig_len, crc)
    return hdr + body


def _unpack_datagram(raw: bytes) -> dict[str, Any]:
    if len(raw) < _HDR_LEN:
        raise ValueError("Packet shorter than PH-NCM header")
    magic, ver, layer, stream_id, pkt_idx, k_req, orig_len, crc = _HDR_STRUCT.unpack_from(raw, 0)
    if magic != CONCEPT_WIRE_MAGIC or ver != 1:
        raise ValueError("Invalid PH-NCM magic/version")
    body = raw[_HDR_LEN:]
    if crc16_ccitt(body) != crc:
        raise ValueError("PH-NCM CRC-16 mismatch")
    return {
        "layer": layer,
        "stream_id": stream_id,
        "pkt_idx": pkt_idx,
        "k_required": k_req,
        "orig_len": orig_len,
        "body": body,
    }


def _gf256_coeff_vector(stream_id: int, repair_idx: int, k: int) -> list[int]:
    """Deterministic non-zero Cauchy-like GF(256) coding vector for repair shard."""
    coeffs: list[int] = []
    for j in range(k):
        # Cauchy matrix entry 1 / (x_i ^ y_j) in GF(256) guarantees MDS independence for small K+R <= 255!
        x = (repair_idx + 1) & 0xFF
        y = (128 + j) & 0xFF
        denom = x ^ y
        if denom == 0:
            denom = ((stream_id + repair_idx + j) % 254) + 1
        coeffs.append(gf_inv(denom))
    return coeffs


def _gf256_encode_shards(
    data: bytes,
    *,
    stream_id: int,
    shard_size: int,
    redundancy_factor: float,
) -> tuple[int, list[tuple[int, bytes]]]:
    """Split ``data`` into K equal shards and emit systematic + Cauchy GF(256) repair shards.

    Each returned item is ``(pkt_idx, coeff_vector_bytes + coded_shard_bytes)``.
    """
    ss = max(16, int(shard_size))
    k = max(1, math.ceil(len(data) / ss))
    if k > 64:
        ss = math.ceil(len(data) / 64)
        k = math.ceil(len(data) / ss)
    padded = data + bytes(k * ss - len(data))
    source_shards = [padded[i * ss : (i + 1) * ss] for i in range(k)]

    total_pkts = max(k, math.ceil(k * max(1.0, float(redundancy_factor))))
    out: list[tuple[int, bytes]] = []

    # Systematic shards (identity rows) -> zero Gaussian cost when no loss!
    for i in range(k):
        coeffs = bytearray(k)
        coeffs[i] = 1
        out.append((i, bytes(coeffs) + source_shards[i]))

    # Cauchy GF(256) linear combination repair shards
    for r in range(total_pkts - k):
        cvec = _gf256_coeff_vector(stream_id, r, k)
        acc = bytearray(ss)
        for j, coef in enumerate(cvec):
            if coef == 0:
                continue
            scaled = scale_bytes(source_shards[j], coef)
            acc = bytearray(xor_bytes(acc, scaled))
        out.append((k + r, bytes(cvec) + bytes(acc)))

    return k, out


def _gf256_solve(k: int, equations: list[tuple[list[int], bytes]]) -> bytes | None:
    """Solve K linear equations over GF(256) via Gauss-Jordan elimination (exact MDS recovery)."""
    if len(equations) < k:
        return None
    shard_len = len(equations[0][1])
    mat_a = [list(eq[0]) for eq in equations]
    mat_b = [bytearray(eq[1]) for eq in equations]
    rows = len(mat_a)

    piv_row = 0
    for col in range(k):
        # Find non-zero pivot
        found = -1
        for r in range(piv_row, rows):
            if mat_a[r][col] != 0:
                found = r
                break
        if found < 0:
            return None  # Rank deficient; need more packets
        if found != piv_row:
            mat_a[piv_row], mat_a[found] = mat_a[found], mat_a[piv_row]
            mat_b[piv_row], mat_b[found] = mat_b[found], mat_b[piv_row]

        # Normalize pivot row to 1
        inv_p = gf_inv(mat_a[piv_row][col])
        if inv_p != 1:
            mat_a[piv_row] = [gf_mul(v, inv_p) for v in mat_a[piv_row]]
            mat_b[piv_row] = bytearray(scale_bytes(mat_b[piv_row], inv_p))

        # Eliminate all other rows in this column
        for r in range(rows):
            if r == piv_row:
                continue
            factor = mat_a[r][col]
            if factor == 0:
                continue
            row_p = mat_a[piv_row]
            mat_a[r] = [mat_a[r][c] ^ gf_mul(factor, row_p[c]) for c in range(k)]
            mat_b[r] = bytearray(xor_bytes(mat_b[r], scale_bytes(mat_b[piv_row], factor)))

        piv_row += 1
        if piv_row == k:
            break

    if piv_row < k:
        return None
    return b"".join(bytes(mat_b[i]) for i in range(k))


def _extract_l0_and_l1(payload_bytes: bytes, rvq: VsaResidualQuantizer, gist_hint: str = "") -> tuple[bytes, bytes]:
    """Build compact L0 concept body (<= 44 B, so total L0 packet <= 64 B!) & L1 structural body."""
    text = payload_bytes.decode("utf-8", errors="replace")
    sha = hashlib.sha256(payload_bytes).digest()
    enc = rvq.encode_text(gist_hint or text[:1024])
    code_6b: bytes = enc["code_6b"]

    # Gist string (max 30 UTF-8 bytes so L0 body = 6 + 8 + 30 = 44 B -> packet = 20 + 44 = 64 B!)
    if gist_hint:
        gist_str = gist_hint.strip()
    else:
        first_line = ""
        for ln in text.splitlines():
            s = ln.strip()
            if s:
                first_line = s
                break
        gist_str = first_line or f"bin:{len(payload_bytes)}B"
    gist_bytes = gist_str.encode("utf-8", errors="ignore")[:30]
    l0_body = code_6b + sha[:8] + gist_bytes

    # L1 structural summary (JSON lines/keys/salient tokens compressed via zlib)
    lines = text.splitlines()
    struct_obj = {
        "sha256_prefix": sha.hex()[:16],
        "anchor": enc["anchor_domain"],
        "orig_bytes": len(payload_bytes),
        "line_count": len(lines),
        "head": [ln[:100] for ln in lines[:4]],
        "tail": [ln[:100] for ln in lines[-2:]] if len(lines) > 4 else [],
    }
    l1_body = zlib.compress(json.dumps(struct_obj, separators=(",", ":")).encode("utf-8"), level=6)
    return l0_body, l1_body


class ConceptWireCodec:
    """Progressive PH-NCM x UEP-RLNC Wire Encoder & Receiver (Organ 1)."""

    def __init__(self, *, rvq: VsaResidualQuantizer | None = None) -> None:
        self._rvq = rvq or VsaResidualQuantizer()

    def encode(
        self,
        payload: bytes | str,
        *,
        stream_id: int | None = None,
        gist_hint: str = "",
        l0_copies: int = 3,
        l1_redundancy: float = 1.6,
        l2_redundancy: float = 1.65,
        shard_size: int = 256,
    ) -> dict[str, Any]:
        """Encode payload into 3 progressive UEP-RLNC layers (L0 -> L1 -> L2 Lossless)."""
        t0 = time.perf_counter()
        raw = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
        sha_hex = hashlib.sha256(raw).hexdigest()
        sid = int(stream_id) if stream_id is not None else int(sha_hex[:8], 16)

        l0_body, l1_body = _extract_l0_and_l1(raw, self._rvq, gist_hint=gist_hint)
        l2_comp = zlib.compress(raw, level=6)
        # Prefix L2 with 32-byte full SHA-256 + 4-byte raw length for lossless proof
        l2_framed = hashlib.sha256(raw).digest() + struct.pack("<I", len(raw)) + l2_comp

        packets: list[ConceptWirePacket] = []

        # Layer 0: 3x repetition of <=64 B Concept Datagram (survives 50%+ loss at 1 RTT!)
        for idx in range(max(1, int(l0_copies))):
            dg = _pack_datagram(LAYER_L0_CONCEPT, sid, idx, 1, len(l0_body), l0_body)
            packets.append(ConceptWirePacket(LAYER_L0_CONCEPT, sid, idx, 1, len(l0_body), dg))

        # Layer 1: UEP GF(256) coded structural skeleton
        k1, l1_shards = _gf256_encode_shards(
            l1_body, stream_id=sid ^ 0x1111, shard_size=min(128, shard_size), redundancy_factor=l1_redundancy
        )
        for idx, body in l1_shards:
            dg = _pack_datagram(LAYER_L1_STRUCTURE, sid, idx, k1, len(l1_body), body)
            packets.append(ConceptWirePacket(LAYER_L1_STRUCTURE, sid, idx, k1, len(l1_body), dg))

        # Layer 2: GF(256) Cauchy RLNC lossless residual tail
        k2, l2_shards = _gf256_encode_shards(
            l2_framed, stream_id=sid ^ 0x2222, shard_size=shard_size, redundancy_factor=l2_redundancy
        )
        for idx, body in l2_shards:
            dg = _pack_datagram(LAYER_L2_RESIDUAL, sid, idx, k2, len(l2_framed), body)
            packets.append(ConceptWirePacket(LAYER_L2_RESIDUAL, sid, idx, k2, len(l2_framed), dg))

        return {
            "ok": True,
            "stream_id": sid,
            "raw_bytes": len(raw),
            "raw_sha256": sha_hex,
            "l0_packet_bytes": packets[0].size(),
            "l0_count": max(1, int(l0_copies)),
            "l1_k": k1,
            "l1_count": len(l1_shards),
            "l2_k": k2,
            "l2_count": len(l2_shards),
            "total_packets": len(packets),
            "total_wire_bytes": sum(p.size() for p in packets),
            "encode_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "packets": packets,
        }

    def new_receiver(self) -> "ConceptWireReceiver":
        return ConceptWireReceiver(rvq=self._rvq)


class ConceptWireReceiver:
    """Progressive receiver: yields actionable L0 gist on packet #1, converges to L2 bit-exact."""

    def __init__(self, *, rvq: VsaResidualQuantizer | None = None) -> None:
        self._rvq = rvq or VsaResidualQuantizer()
        self.l0_decoded: dict[str, Any] | None = None
        self.l1_decoded: dict[str, Any] | None = None
        self.l2_payload: bytes | None = None
        self.l2_sha256: str | None = None
        self._l1_k: int = 0
        self._l1_len: int = 0
        self._l1_eqs: list[tuple[list[int], bytes]] = []
        self._l2_k: int = 0
        self._l2_len: int = 0
        self._l2_eqs: list[tuple[list[int], bytes]] = []
        self.packets_received: int = 0
        self.first_l0_packet_no: int | None = None
        self.first_l1_packet_no: int | None = None
        self.l2_converged_packet_no: int | None = None

    def feed(self, packet: ConceptWirePacket | bytes) -> dict[str, Any]:
        raw = packet.raw_bytes if isinstance(packet, ConceptWirePacket) else bytes(packet)
        parsed = _unpack_datagram(raw)
        self.packets_received += 1
        layer = parsed["layer"]
        body = parsed["body"]

        if layer == LAYER_L0_CONCEPT and self.l0_decoded is None:
            code_6b = body[:RVQ_CODE_BYTES]
            sha_prefix = body[RVQ_CODE_BYTES : RVQ_CODE_BYTES + 8].hex()
            gist = body[RVQ_CODE_BYTES + 8 :].decode("utf-8", errors="replace")
            from .vsa_rvq import unpack_rvq_6b

            unpacked = unpack_rvq_6b(code_6b)
            self.l0_decoded = {
                "anchor_domain": unpacked["anchor_domain"],
                "rvq_hex": unpacked["hex"],
                "rvq_tuple": [unpacked["c1"], unpacked["c2"], unpacked["c3"]],
                "sha256_prefix": sha_prefix,
                "gist": gist,
            }
            self.first_l0_packet_no = self.packets_received

        elif layer == LAYER_L1_STRUCTURE and self.l1_decoded is None:
            k = parsed["k_required"]
            self._l1_k = k
            self._l1_len = parsed["orig_len"]
            cvec = list(body[:k])
            shard = body[k:]
            self._l1_eqs.append((cvec, shard))
            if len(self._l1_eqs) >= k:
                solved = _gf256_solve(k, self._l1_eqs)
                if solved is not None:
                    raw_l1 = zlib.decompress(solved[: self._l1_len])
                    self.l1_decoded = json.loads(raw_l1.decode("utf-8"))
                    self.first_l1_packet_no = self.packets_received

        elif layer == LAYER_L2_RESIDUAL and self.l2_payload is None:
            k = parsed["k_required"]
            self._l2_k = k
            self._l2_len = parsed["orig_len"]
            cvec = list(body[:k])
            shard = body[k:]
            self._l2_eqs.append((cvec, shard))
            if len(self._l2_eqs) >= k:
                solved = _gf256_solve(k, self._l2_eqs)
                if solved is not None:
                    framed = solved[: self._l2_len]
                    expected_sha = framed[:32].hex()
                    expected_len = struct.unpack_from("<I", framed, 32)[0]
                    decomp = zlib.decompress(framed[36:])
                    actual_sha = hashlib.sha256(decomp).hexdigest()
                    if len(decomp) == expected_len and actual_sha == expected_sha:
                        self.l2_payload = decomp
                        self.l2_sha256 = actual_sha
                        self.l2_converged_packet_no = self.packets_received

        return self.state()

    def state(self) -> dict[str, Any]:
        if self.l2_payload is not None:
            stage = "L2_LOSSLESS_VERIFIED"
        elif self.l1_decoded is not None:
            stage = "L1_STRUCTURE_READY"
        elif self.l0_decoded is not None:
            stage = "L0_GIST_READY"
        else:
            stage = "WAITING"
        return {
            "ok": True,
            "stage": stage,
            "packets_received": self.packets_received,
            "l0_ready": self.l0_decoded is not None,
            "l1_ready": self.l1_decoded is not None,
            "l2_verified": self.l2_payload is not None,
            "first_l0_packet_no": self.first_l0_packet_no,
            "first_l1_packet_no": self.first_l1_packet_no,
            "l2_converged_packet_no": self.l2_converged_packet_no,
            "l0": self.l0_decoded,
            "l1": self.l1_decoded,
            "l2_sha256": self.l2_sha256,
            "l2_bytes": len(self.l2_payload) if self.l2_payload is not None else 0,
        }


def simulate_lossy_channel(
    payload: bytes | str,
    *,
    loss_rate: float = 0.30,
    seed: int = 42,
    rtt_ms: float = 5.3,
    gist_hint: str = "",
) -> dict[str, Any]:
    """Deterministic A/B simulation over a lossy UDP channel (PH-NCM vs flat All-or-Nothing)."""
    codec = ConceptWireCodec()
    enc = codec.encode(payload, gist_hint=gist_hint)
    packets: list[ConceptWirePacket] = enc["packets"]
    rng = random.Random(int(seed))
    lr = max(0.0, min(0.85, float(loss_rate)))

    delivered: list[ConceptWirePacket] = []
    dropped = 0
    for pkt in packets:
        if rng.random() < lr:
            dropped += 1
            continue
        delivered.append(pkt)

    rx = codec.new_receiver()
    for pkt in delivered:
        rx.feed(pkt)
    st = rx.state()

    # Estimate time-to-first-actionable-gist: L0 arrives in 1 RTT if any L0 survived
    l0_latency_ms = round(float(rtt_ms), 2) if st["l0_ready"] else None
    # Compare to flat TCP/ARQ All-or-Nothing (must recover all drops before yielding 1st byte)
    flat_retransmit_rtts = 1 + (1 if dropped > 0 else 0) + (1 if lr >= 0.25 else 0)
    flat_latency_ms = round(float(rtt_ms) * flat_retransmit_rtts, 2)

    return {
        "ok": True,
        "loss_rate": lr,
        "seed": seed,
        "packets_sent": len(packets),
        "packets_dropped": dropped,
        "packets_delivered": len(delivered),
        "l0_packet_bytes": enc["l0_packet_bytes"],
        "l0_ready": st["l0_ready"],
        "l1_ready": st["l1_ready"],
        "l2_verified": st["l2_verified"],
        "bit_exact": st["l2_sha256"] == enc["raw_sha256"],
        "l0_first_gist_ms": l0_latency_ms,
        "flat_all_or_nothing_ms": flat_latency_ms,
        "first_gist_speedup_x": round(flat_latency_ms / l0_latency_ms, 2) if l0_latency_ms else 0.0,
        "first_l0_packet_no": st["first_l0_packet_no"],
        "l2_converged_packet_no": st["l2_converged_packet_no"],
        "l0": st["l0"],
        "raw_sha256": enc["raw_sha256"],
    }
