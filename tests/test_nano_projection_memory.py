"""Prove UTF-8 and line-number parity while bounding projection memory."""
import hashlib
import random
import tracemalloc

import pytest

from chimera_tp.omega_spine import nano_projection as projection


def test_bytes_and_spans_match_text_reference():
    rng = random.Random(36139)
    chars = ("D", "ứ", "\n", "\r", "\r\n", "🍐", "\ufeff", "\0", " ", "\u2028", "\v", "字")
    for _ in range(2500):
        text = "".join(rng.choices(chars, k=rng.randrange(100)))
        raw = (b"\xef\xbb\xbf" if rng.randrange(2) else b"") + text.encode()
        reference = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        data = projection._source_bytes(raw)
        assert data == reference.encode()
        assert projection._normalized(raw) == reference
        lines = reference.split("\n")
        for _ in range(5):
            start = rng.randrange(1, len(lines) + 3)
            end = rng.randrange(start, len(lines) + 4)
            assert projection._source_span(data, start, end).decode() == "\n".join(lines[start - 1:end])


def test_warm_read_checks_digest_and_avoids_whole_source_decode(tmp_path, monkeypatch):
    file = tmp_path / "work.py"
    body = "def lấy():\r\n    return '🦔'\r\n"
    raw = b"\xef\xbb\xbf" + body.encode() + b"# " + (b"Z" * 1_800_000) + "𐐀".encode()
    file.write_bytes(raw)
    first = projection.project_file(file, focus="lấy")
    assert first["content"] == body.replace("\r\n", "\n").rstrip()
    assert first["source_bytes"] == len(raw) and first["total_lines"] == 3
    assert first["sha256"] == hashlib.sha256(raw).hexdigest()

    def no_validation(_):
        pytest.fail("unexpected second decode of checked source")

    monkeypatch.setattr(projection, "_check_utf8", no_validation)
    tracemalloc.start()
    try:
        second = projection.project_file(file, focus="lấy")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert second == dict(first, cache_hit=True)
    assert peak < 7 * 1024**2, peak
    file.write_bytes(raw.replace(b"Z", b"W", 1))
    with pytest.raises(ValueError, match="source changed"):
        projection.project_file(file, focus="lấy", expected=first["sha256"])


@pytest.mark.parametrize("bad", [b"\xff", b"\xf0\x9f", b"\xed\xa0\x80", b"\xc0\x80", b"\x80"])
def test_invalid_bytes_outside_focus_never_get_cached(tmp_path, monkeypatch, bad):
    file = tmp_path / "work.js"
    raw = b"function ok() {}\n//" + b"a" * 120000 + bad
    file.write_bytes(raw)

    def no_parser(*args):
        pytest.fail("invalid UTF-8 reached the JS parser")

    monkeypatch.setattr(projection, "_worker", no_parser)
    with pytest.raises(UnicodeDecodeError):
        projection.project_file(file, focus="ok", zoom=True)
    assert not any(k[1] == hashlib.sha256(raw).hexdigest() for k in projection._CACHE)


def _peak(fn, *args, **kwargs):
    tracemalloc.start()
    try:
        value = fn(*args, **kwargs)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return value, peak


def test_long_unicode_lines_decode_only_visible_page(tmp_path):
    target = tmp_path / "huge.py"
    source = b"def demo(): return '" + b"a" * 2_100_000 + "🚲'".encode()
    target.write_bytes(source)
    first = projection.project_file(target, focus="demo")
    assert not first["complete"] and first["view_bytes"] == len(source)
    assert first["content"].encode() == source[:first["next_offset"]]
    with pytest.raises(ValueError, match="continuation requires sha256"):
        projection.project_file(target, focus="demo", offset=65535)
    for offset in (0, 65535, len(source) - 10):
        page, peak = _peak(projection.project_file, target, focus="demo", offset=offset, expected=first["sha256"])
        assert peak < 7 * 1024**2
        assert page["content"].encode() == source[offset:page["next_offset"]]
        assert page["page"]["left_cut"] == bool(offset)
        assert page["page"]["right_cut"] == (page["next_offset"] is not None)
    with pytest.raises(ValueError, match="boundary"):
        projection.project_file(target, focus="demo", offset=len(source) - 3, expected=first["sha256"])


def test_anchor_transport_round_trip_exact_and_bounded():
    import json
    from chimera_tp.omega_spine import nano_patch

    data = (b"\xef\xbb\xbf" + b"/" * 32767 + "💡".encode()
            + b'\\\t\\\r\n"\n\x01\x00\r' + b"x" * 1_650_000 + "💬".encode())
    packed, peak = _peak(nano_patch._payload, data, ".ts", "đồ", 3)
    assert json.loads(packed) == dict(source=projection._normalized(data), symbol="đồ", format="ts", section=3)
    assert peak < 5 * 1024**2
    with pytest.raises(UnicodeDecodeError):
        nano_patch._payload(data + b"\xff", ".ts", "abc", None)


def test_long_log_only_keeps_heads_and_validates_discarded_tails(tmp_path):
    from chimera_tp.omega_spine import nano_review

    log = tmp_path / "k.log"
    prefix = b"x" * 2048
    raw = (prefix + b"\r\n" + prefix + b"FAILED hidden\r" + b"x" * 3_400_000
           + "💻\r\nFAILED tests/foo.py::visible\n".encode())
    log.write_bytes(raw)
    receipt, peak = _peak(nano_review.review, log, "nano_test_zoom", exit_code=1)
    assert receipt["lines"] == 4 and receipt["cases"] == ["4 FAILED tests/foo.py::visible"]
    assert receipt["raw_ref"] == hashlib.sha256(raw).hexdigest()
    assert peak < 3 * 1024**2
    log.write_bytes(prefix + b"y" * 1_000_000 + b"\xfe\n")
    with pytest.raises(UnicodeDecodeError):
        nano_review.review(log, "nano_test_zoom", exit_code=1)


def test_chunk_boundaries_and_embedded_code_match_worker_input(tmp_path, monkeypatch):
    target = tmp_path / "widget.py"
    data = b"#" * 65535 + "💾\r\n# <ScRipt>\r# </script>\r\n".encode()
    target.write_bytes(b"\xef\xbb\xbf" + data)
    calls = []

    def parse(argv, buf, timeout):
        calls.append((argv[-1], buf))
        return dict(records=[], points=[], warnings=[])

    monkeypatch.setattr(projection, "_worker", parse)
    monkeypatch.setattr(projection, "_adapter", lambda: target)
    monkeypatch.setattr(projection.shutil, "which", lambda _: "node")
    result = projection.project_file(target)
    expected = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    assert calls == [("--parse", expected), ("embedded", expected)]
    assert result["total_lines"] == 3 and not result["warnings"]
