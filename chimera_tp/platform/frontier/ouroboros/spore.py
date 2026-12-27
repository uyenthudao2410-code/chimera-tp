"""Offline loopback harness. No audio devices, browser, radio or network access."""

from __future__ import annotations

import base64
import hashlib
import itertools
import struct
import zlib

from ....legacy.singularity_airgap_crypto import AirGapFountainBridge as Bridge
from ....legacy.singularity_airgap_crypto import _PKT_HDR, _crc16_ccitt
from ....native import fsk_demod_bits

_SEGMENT = 512
_K, _N = 4, 6
_BATCH = struct.Struct("!4s32sIHH")
_PACKET_BYTES = _PKT_HDR.size + _K + (_SEGMENT + 2 + _K - 1) // _K
_FRAME_BYTES = _BATCH.size + _PACKET_BYTES + 4
_MAX_BYTES = 512 * 1024


def frames(seed):
    """Fixed-length frames, segmented to fit CH8A's uint8 block length."""
    if not 0 < len(seed) <= _MAX_BYTES:
        raise ValueError("unsupported frame payload")
    digest = hashlib.sha256(seed).digest()
    for index, start in enumerate(range(0, len(seed), _SEGMENT)):
        part = seed[start:start + _SEGMENT].ljust(_SEGMENT, b"\0")
        packets, _ = Bridge.encode_fountain_packets(part, k=_K, m=_N)
        for seq, packet in enumerate(packets):
            frame = _BATCH.pack(b"OSP1", digest, len(seed), index, seq) + packet
            yield frame + struct.pack("!I", zlib.crc32(frame))


def _parse(frame):
    if len(frame) != _FRAME_BYTES or zlib.crc32(frame[:-4]) != int.from_bytes(frame[-4:], "big"):
        return None
    magic, digest, length, index, seq = _BATCH.unpack_from(frame)
    if magic != b"OSP1" or not index * _SEGMENT < length <= _MAX_BYTES or seq >= _N:
        return None
    header = _PKT_HDR.unpack_from(frame, _BATCH.size)
    data = frame[_BATCH.size + _PKT_HDR.size:-4]
    if header != (b"CH8A", seq, _K, len(data) - _K, _crc16_ccitt(data)):
        return None
    return (digest, length), index, seq, {
        "seq": seq, "k": _K, "block_len": header[3], "coeffs": data[:_K], "data": data[_K:],
    }


def recover(incoming):
    stream = None
    groups = {}
    for frame in incoming:
        item = _parse(frame)
        if item is None:
            continue
        identity, index, seq, packet = item
        if stream is not None and stream != identity:
            raise ValueError("mixed seed streams")
        stream = identity
        groups.setdefault(index, {})[seq] = packet
    if stream is None:
        raise ValueError("no valid frames")
    digest, size = stream
    result = bytearray()
    for index in range((size + _SEGMENT - 1) // _SEGMENT):
        packets = groups.get(index, {})
        for candidate in itertools.combinations(packets.values(), _K):
            try:
                raw = Bridge.recover_from_fountain(list(candidate))
            except (ValueError, RuntimeError, ArithmeticError):
                continue
            if len(raw) == _SEGMENT:
                result.extend(raw)
                break
        else:
            raise ValueError(f"segment {index} requires more independent packets")
    result = bytes(result[:size])
    if hashlib.sha256(result).digest() != digest:
        raise ValueError("recovered seed mismatch")
    return result


def pcm_loopback(frame):
    """One aligned 48 kHz PCM frame at a time. Never allocate a whole recording."""
    if _parse(frame) is None:
        raise ValueError("bad frame")
    pcm = Bridge.packets_to_pcm([frame])
    bits = fsk_demod_bits(pcm)
    if len(bits) != len(frame) * 8:
        raise ValueError("unexpected demodulated length")
    return bytes(sum(bits[i + j] << (7 - j) for j in range(8)) for i in range(0, len(bits), 8))


def qr_text(frame):
    if _parse(frame) is None:
        raise ValueError("bad frame")
    return "OSP1:" + base64.b32encode(frame).decode("ascii").rstrip("=")


def from_qr(text):
    if not text.startswith("OSP1:") or len(text) != 5 + (_FRAME_BYTES * 8 + 4) // 5:
        raise ValueError("bad QR header")
    encoded = text[5:]
    frame = base64.b32decode(encoded + "=" * (-len(encoded) % 8))
    if qr_text(frame) != text:
        raise ValueError("bad QR frame")
    return frame


def verified_qr(frame):
    """Render one local frame. Accept only an exact independent decoder round trip.

    Optional qrcode/Pillow and OpenCV dependencies stay out of the daemon.
    Try alternate standard QR masks when the detector misses an aligned raster.
    This verifies an in-memory symbol, not camera performance.
    """
    import cv2
    import numpy as np
    import qrcode

    expected = qr_text(frame)
    detector = cv2.QRCodeDetector()
    for mask in range(8):
        symbol = qrcode.QRCode(
            box_size=8, border=4, mask_pattern=mask,
            error_correction=qrcode.constants.ERROR_CORRECT_L,
        )
        symbol.add_data(expected, optimize=0)
        symbol.make()
        pixels = np.array(symbol.make_image().convert("L"))
        try:
            text, _, _ = detector.detectAndDecode(pixels)
        except (UnicodeError, cv2.error):
            continue
        if text == expected:
            return pixels
    raise ValueError("unable to verify the QR symbol under any mask")
