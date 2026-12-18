"""Numerical checks for synthetic bandwidth and ACK timing. No network required."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL.Image")

from benchmarks.remote_variable_link import VariableLink


@pytest.mark.parametrize(("at", "size", "delay"), [
    (0, 1_975_000, 1.0),
    (6, 375_000, 1.0),
    (5.5, 1_175_000, 1.0),
    (11.5, 375_000, 1.45),
    (12.1, 375_000, 1.35),
    (12.2, 0, 0.0),
    (17.5, 2_162_500, 1.5),
])
def test_link_serialization_across_rate_boundaries(at, size, delay):
    assert VariableLink.transfer_seconds(at, size) == pytest.approx(delay, abs=1e-9)


def test_pause_recovery_uses_fresh_capture_and_excludes_queued_frames():
    link = VariableLink()

    def submit(seq, tick, level, width):
        packet = bytearray(30)
        packet[0] = 0x48
        packet[1] = 0x10 | level << 5
        packet[8:10] = width.to_bytes(2, "big")
        link.submitted(seq, tick, packet)

    submit(1, 5.7, 0, 1366)
    submit(2, 11.97, 3, 1280)
    submit(3, 12.10, 3, 1280)
    submit(4, 12.51, 3, 1280)
    submit(5, 12.56, 3, 1280)
    submit(6, 40, 0, 1366)
    # A cumulative ACK can omit a superseded frame.
    for seq, delay_ms in [(1, 35), (3, 390), (4, 65), (5, 60), (6, 42)]:
        link.displayed(seq, delay_ms)
    report = link.report()
    assert report["fresh_after_pause_ms"] == 125
    assert [c["level"] for c in report["changes"]] == [0, 3, 0]
    phases = {p["name"]: p for p in report["phases"]}
    assert phases["limited"]["draws"] == 0
    assert phases["pause_and_catchup"]["draws"] == 3
    assert phases["pause_and_catchup"]["median_ms"] == 65
    assert phases["pause_and_catchup"]["p95_ms"] == 390
    assert phases["final"]["widths"] == [1366]
