"""Cross-platform evidence checks for synthetic Windows to WSL2 TCP trials."""
import ast
from collections import Counter
from types import SimpleNamespace

import pytest

from benchmarks import bench_display_win_tcp as tcp


def test_guest_is_self_contained_and_uses_nodelay_for_replies():
    script = ast.parse(tcp.RECEIVER)
    assert not any(isinstance(n, ast.Name) and n.id == "nagle" for n in ast.walk(script))
    assert "socket.TCP_NODELAY, 1)" in tcp.RECEIVER
    assert tcp.TCP_INFO_V0.size == 88


def test_balanced_schedule_alternates_loss_and_order():
    samples = list(tcp.schedule(4))
    assert len(samples) == 32
    assert Counter((lost, limit) for _, lost, limit in samples) == {
        (lost, limit): 4 for lost in (False, True) for limit in range(4)
    }
    assert samples[:3] == [(1, True, 0), (1, True, 1), (1, True, 2)]
    assert samples[8][1] is False
    assert [n for _, _, n in samples[:4]] == [n for _, _, n in samples[12:16]][::-1]


def trial(size=15, probes=1, lost=True):
    return dict(
        ms=30.5, probes=probes, limit=2, loss=lost, mss=1240, probe_size=size,
        sent=55 + probes * size, received=580 + probes * 11,
        delta=dict(retransmitted_bytes=55 if lost else 0, fast_retrans=int(lost),
                   duplicate_acks=int(lost), timeouts=0),
    )


@pytest.mark.parametrize("size,probes,retransmitted", [
    (15, 0, 55), (15, 1, 55), (15, 1, 70), (15, 2, 85), (1536, 1, 1240), (1536, 2, 1240),
])
def test_retransmission_accounting_uses_measured_segment_size(size, probes, retransmitted):
    row = trial(size, probes)
    row["delta"]["retransmitted_bytes"] = retransmitted
    if not probes:
        row["delta"].update(fast_retrans=0, duplicate_acks=0)
    tcp.verify(row)
    tcp.verify(trial(size, probes, False))
    if size > 1240:
        row.pop("mss")
        with pytest.raises(ValueError):
            tcp.verify(row)


@pytest.mark.parametrize("field,value", [
    ("ms", float("nan")), ("ms", True), ("ms", -1), ("ms", 1600), ("probe_size", 16),
    ("loss", 1), ("loss", False), ("limit", 0), ("limit", True), ("limit", 4),
    ("probes", True), ("probes", -1), ("probes", 2), ("sent", 71), ("sent", 70.0),
    ("received", 580), ("mss", None), ("mss", 0), ("mss", 70000), ("delta", {}),
    ("delta", None), ("delta.retransmitted_bytes", 54), ("delta.retransmitted_bytes", 0),
    ("delta.retransmitted_bytes", 1240), ("delta.duplicate_acks", -1), ("delta.timeouts", -1),
    ("delta.fast_retrans", True), ("delta.unknown", 1),
])
def test_corrupted_trial_rejected(field, value):
    data = trial()
    if field.startswith("delta."):
        data["delta"][field.split(".")[1]] = value
    else:
        data[field] = value
    with pytest.raises(ValueError):
        tcp.verify(data)


@pytest.mark.parametrize("counter", ["fast_retrans", "timeouts"])
def test_clean_trial_cannot_have_loss_evidence(counter):
    data = trial(lost=False)
    data["delta"][counter] = 1
    with pytest.raises(ValueError):
        tcp.verify(data)


def test_staged_trial_requires_one_short_then_one_complete_segment():
    row = trial(probes=2)
    row.update(staged=True, sent=55 + 15 + 1536, probe_ms=[20.0, 36.01], ms=45.5)
    row["delta"]["retransmitted_bytes"] = 1240
    tcp.verify(row)
    for updates in (
        {"limit": 3}, {"sent": 85}, {"probe_size": 1536}, {"staged": 1},
        {"probe_ms": [20]}, {"probe_ms": [20, 27]}, {"probe_ms": [20, 49]},
        {"probe_ms": [20, float("nan")]}, {"probe_ms": [20, True]},
    ):
        with pytest.raises(ValueError):
            tcp.verify(dict(row, **updates))


def test_partial_reply_complete_or_rejected():
    data = iter([b"F", b"FF", b"F", b""])
    stream = SimpleNamespace(recv=lambda n: next(data))
    assert tcp.read(stream, 3) == b"FFF"
    with pytest.raises(OSError, match="truncated"):
        tcp.read(stream, 2)
