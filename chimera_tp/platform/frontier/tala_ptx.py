"""Exact signed-int8 bank times wide absorbed queries on the reserved-aware CUDA worker."""

from array import array
import hashlib

# One base/stage bank upload per batch. Each projected coefficient is split
# into four signed base-128 digits. All dp4a accumulators fit signed int32;
# reconstruction with signed 64-bit arithmetic also covers -128 input lanes.
_SOURCE = b"""
.version 6.4
.target sm_75
.address_size 64

.visible .entry tala_scores(
    .param .u64 bank, .param .u64 digits, .param .u64 output,
    .param .u32 rows, .param .u32 queries, .param .u32 words
) {
    .reg .pred flag;
    .reg .b32 n, nq, w, tid, idx, row, query, i, plane, byteword, digit, acc, offset, shift;
    .reg .b64 b, q, dest, bp, qp, step, part, total;
    ld.param.u64 b, [bank];
    ld.param.u64 q, [digits];
    ld.param.u64 dest, [output];
    ld.param.u32 n, [rows];
    ld.param.u32 nq, [queries];
    ld.param.u32 w, [words];
    mov.u32 idx, %ctaid.x;
    mov.u32 i, %ntid.x;
    mov.u32 tid, %tid.x;
    mad.lo.u32 idx, idx, i, tid;
    mul.lo.u32 i, n, nq;
    setp.ge.u32 flag, idx, i;
    @flag bra DONE;
    rem.u32 row, idx, n;
    div.u32 query, idx, n;
    mov.u32 plane, 0;
    mov.u64 total, 0;
PLANE:
    mul.lo.u32 offset, row, w;
    mul.wide.u32 step, offset, 4;
    add.u64 bp, b, step;
    mad.lo.u32 offset, query, 4, plane;
    mul.lo.u32 offset, offset, w;
    mul.wide.u32 step, offset, 4;
    add.u64 qp, q, step;
    mov.u32 i, 0;
    mov.u32 acc, 0;
DOT:
    ld.global.u32 byteword, [bp];
    ld.global.u32 digit, [qp];
    dp4a.s32.s32 acc, byteword, digit, acc;
    add.u64 bp, bp, 4;
    add.u64 qp, qp, 4;
    add.u32 i, i, 1;
    setp.lt.u32 flag, i, w;
    @flag bra DOT;
    cvt.s64.s32 part, acc;
    mul.lo.u32 shift, plane, 7;
    shl.b64 part, part, shift;
    add.s64 total, total, part;
    add.u32 plane, plane, 1;
    setp.lt.u32 flag, plane, 4;
    @flag bra PLANE;
    mul.wide.u32 step, idx, 8;
    add.u64 dest, dest, step;
    st.global.s64 [dest], total;
DONE:
    ret;
}
""" + bytes(1)


def run(reactor, bank, projected):
    rows, count = len(bank), len(projected)
    width = len(bank[0]) if rows else 0
    if not (1 <= rows <= 4096 and 1 <= count <= 64 and 1 <= width <= 1024
            and rows * width <= 2**19 and rows * count <= 65536):
        raise ValueError("unsupported latent batch shape")
    if any(len(row) != width or any(type(x) is not int or not -128 <= x <= 127 for x in row)
           for row in bank):
        raise ValueError("bank must contain int8 rows")
    if any(len(row) != width or any(type(x) is not int or abs(x) > 4194304 for x in row)
           for row in projected):
        raise ValueError("invalid projected queries")
    words = (width + 3) // 4
    padding = [0] * (4 * words - width)
    packed = array("b")
    for row in bank:
        packed.extend(row)
        packed.extend(padding)
    digits = array("b")
    for query in projected:
        higher = list(query)
        for _ in range(4):
            digit = [(v + 64) % 128 - 64 for v in higher]
            digits.extend(digit)
            digits.extend(padding)
            higher = [(v - d) // 128 for v, d in zip(higher, digit)]
    out = array("q", [0]) * (rows * count)
    reactor._launch("tala_scores", [packed, digits, out, rows, count, words],
                    (len(out) + 127) // 128, 128, out, source=_SOURCE,
                    retain_first=(rows, width, hashlib.sha256(packed).digest()))
    return [out[i:i + rows].tolist() for i in range(0, len(out), rows)]


def run_binary(reactor, *, bank_digest, bank_padded, digits_bytes, rows, width, count):
    """Zero-JSON binary execution path; supports resident VRAM bank_id cache hits."""
    if not (1 <= rows <= 4096 and 1 <= count <= 64 and 1 <= width <= 1024
            and rows * width <= 2**19 and rows * count <= 65536):
        raise ValueError("unsupported latent batch shape")
    words = (width + 3) // 4
    expected_bank = rows * words * 4
    expected_digits = count * 4 * words * 4
    if len(digits_bytes) != expected_digits:
        raise ValueError("invalid binary digits buffer length")
    if bank_padded is not None:
        if len(bank_padded) != expected_bank:
            raise ValueError("invalid binary bank buffer length")
        packed = array("b")
        packed.frombytes(bank_padded)
        digest_bytes = hashlib.sha256(bank_padded).digest()
        if bank_digest is not None and digest_bytes != bank_digest:
            raise ValueError("binary bank digest mismatch")
    else:
        if bank_digest is None or len(bank_digest) != 32:
            raise ValueError("resident bank hit requires 32-byte digest")
        packed = None
        digest_bytes = bank_digest
    digits = array("b")
    digits.frombytes(digits_bytes)
    out = array("q", [0]) * (rows * count)
    reactor._launch(
        "tala_scores",
        [packed, digits, out, rows, count, words],
        (len(out) + 127) // 128,
        128,
        out,
        source=_SOURCE,
        retain_first=(rows, width, digest_bytes),
    )
    return out
