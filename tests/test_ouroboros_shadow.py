"""Proof validation, mutation tests and end-to-end CLI coverage of local A/B runs."""

from copy import deepcopy
import json

import pytest

from chimera_tp.platform.frontier.ouroboros import cli, shadow

pytest.importorskip("nacl.signing")


@pytest.fixture
def corpus(tmp_path):
    files = ["a.py", "b.py", "c.py", "test.py"]
    for name in files:
        (tmp_path / name).write_text((name + " x = 4\n") * 50, encoding="utf8")
    return files


def test_signed_cli_and_out_of_band_key(tmp_path, corpus, capsys):
    out = tmp_path / "run.json"
    cmd = ["shadow", "--repo", str(tmp_path), "--pairs", "5", "--output", str(out),
           "--decision", str(tmp_path / "test.py"), "--ring", str(tmp_path / "absent"), *corpus]
    assert cli.main(cmd) == 0
    signed = json.loads(capsys.readouterr().out)
    assert signed == json.loads(out.read_bytes())
    body = signed["payload"]
    assert not body["auto_activated"]
    assert not body["endocrine"]["valid"]
    assert body["fleet"]["hint_payload_bytes"] < body["fleet"]["inline_payload_bytes"]
    assert body["lastpage"]["tiered_bytes"] < body["lastpage"]["plain_bytes"]
    assert body["lastpage"]["restored_files"] == 4
    assert len(body["fleet"]["samples_ns"]) == len(body["lastpage"]["samples_ns"]) == 5
    assert "x = 4" not in out.read_text(encoding="utf8")
    assert cli.main(["verify", str(out), "--verify-key", signed["verify_key"]]) == 0
    assert cli.main(["verify", str(out), "--verify-key", "ff" * 32]) == 2
    assert cli.main(cmd) == 2
    assert json.loads(out.read_bytes()) == signed


def test_signature_covers_measurements_and_metadata(tmp_path, corpus):
    signed = shadow.measure(tmp_path, corpus, decision="only this decision", repeats=5)
    for field in ("auto_activated", "stage", "input_sha256", "fleet", "lastpage"):
        tampered = deepcopy(signed)
        tampered["payload"][field] = True
        with pytest.raises(ValueError, match="invalid signed"):
            shadow.verify(tampered, signed["verify_key"])
    signed["payload"]["fleet"]["samples_ns"][0] = [1, 2]
    inconsistent = shadow._sign(signed["payload"])
    with pytest.raises(ValueError):
        shadow.verify(inconsistent, inconsistent["verify_key"])


def test_reject_invalid_selection_and_changed_inputs(tmp_path, corpus, monkeypatch):
    for files in [corpus[:2], corpus + [corpus[0]], [str(tmp_path / "test.py"), *corpus]]:
        with pytest.raises(ValueError):
            shadow.measure(tmp_path, files, decision="x", repeats=5)
    original = shadow._paging

    def change_file(*args):
        measured = original(*args)
        (tmp_path / "a.py").write_bytes(b"changed")
        return measured

    monkeypatch.setattr(shadow, "_paging", change_file)
    with pytest.raises(ValueError, match="workspace changed"):
        shadow.measure(tmp_path, corpus, decision="x", repeats=5)


def test_alternating_order_and_disagreement():
    seen = []

    def arm(name):
        seen.append(name)
        return 42

    shadow._pairs(lambda: arm("A"), lambda: arm("B"), 5)
    assert "".join(seen) == "AB" + "ABBAABBAAB"
    with pytest.raises(ValueError):
        shadow._pairs(lambda: 1, lambda: 2, 5)
