"""No Google login or remote execution is required for these control-plane tests."""

import hashlib
import json
import subprocess
from types import SimpleNamespace

import pytest

from chimera_tp.platform.frontier.ouroboros import cli, colab
from chimera_tp.platform.frontier.ouroboros.cloud_trial import MODEL, REV, paired_stats, prompts
from chimera_tp.platform.frontier.ouroboros.colab_job import build_job, verify_result


def smoke(nonce="session"):
    def row(depth):
        return dict(output_tokens=0, median_ms=3, peak_bytes=32000, retained_bytes=8192,
                    stop="single" if depth == 1 else "limit", residuals=[1.0] * (depth - 1),
                    passes=depth, layer_calls=24 * depth)

    return {"kind": "smoke", "nonce": nonce, "gpu": "Tesla T4", "gpu_bytes": 15000000000,
            "torch": "test", "transformers": "4.57.6", "smoke": {str(x): row(x) for x in (1, 10)}}


def quality():
    cases = list(prompts())
    rows = {n: [(label, i % 3 != 0, 1.25) for i, (label, _, _) in enumerate(cases)]
            for n in (1, 3, 5, 10)}
    return {
        **smoke(), "kind": "quality", "revision": REV, "model": MODEL,
        "layers": 32, "parameters": 8030269952, "validated_files": 7,
        "dtype": "float16", "execution": "streamed", "peak_bytes": 1024**3,
        "quality": {"corpus_sha256": hashlib.sha256(json.dumps(cases).encode()).hexdigest(),
                    "metric": "next_token_full_vocabulary_top1_and_nll", "depths": paired_stats(rows),
                    "alpha": 0.2, "pass_s": [3] * 10, "residuals": [1.5] * 9},
    }


class Client:
    def __init__(self, root):
        self.state_dir = root
        self.sessions_config_path = root / "test.json"
        self.active = 0
        self.rate = 0.0
        self.commands = []
        self.email = "test@example.org"
        self.sessions = []

    def find_colab_bin(self):
        return "colab"

    def _run_colab(self, argv, **kwargs):
        self.commands.append(argv)
        return SimpleNamespace(returncode=0, stdout="Email: " + self.email + "\nVersion: 0.8.1")

    def list_sessions(self):
        return {"ok": True, "sessions": self.sessions}

    def get_usage(self):
        return {"available": True, "balance_cu": 15.0, "usage_rate_hr": self.rate,
                "active_assignments": self.active}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(colab, "fast_egress_fuse", lambda **kw: (True, "ok"))
    monkeypatch.setattr(colab, "tquota_match", lambda email: {"matched_enabled": False})
    return Client(tmp_path)


def test_status_redacts_identity_and_never_starts_a_session(client):
    info = colab.probe(client)
    assert info["cli_version"] == "0.8.1"
    assert "example.org" not in json.dumps(info)
    assert client.commands == [["whoami"], ["version"]]


def test_tquota_status_can_gate_before_spending(client, monkeypatch, capsys):
    monkeypatch.setattr(colab, "bridge", lambda: client)
    assert cli.main(["colab", "status", "--require-tquota"]) == 1
    receipt = json.loads(capsys.readouterr().out)
    assert not receipt["ok"] and receipt["authenticated"]
    assert receipt["error"] == "tquota_identity_not_enabled"
    assert client.commands == [["whoami"], ["version"]]
    monkeypatch.setattr(colab, "tquota_match", lambda _: {"matched_enabled": True})
    assert cli.main(["colab", "status", "--require-tquota"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]


def test_tquota_only_returns_counts_and_matches(monkeypatch):
    class Local:
        status = 200

        def __init__(self, host, port, timeout):
            assert (host, port) == ("127.0.0.1", 12500)

        def request(self, method, path, **kwargs):
            assert method == "GET" and path == "/api/accounts"

        def getresponse(self):
            return self

        def read(self, limit):
            return json.dumps({"accounts": [
                {"provider": "gemini", "email": "X@test", "enabled": True, "token": "secret"},
                {"provider": "other", "enabled": True}, {"provider": "antigravity", "enabled": False},
            ]}).encode()

        def close(self):
            pass

    monkeypatch.setattr(colab.http.client, "HTTPConnection", Local)
    assert colab.tquota_match("x@test") == {
        "available": True, "matched": True, "enabled": 1, "matched_enabled": True, "gemini_entries": 2,
    }


@pytest.mark.parametrize("budget", [None, True, 0, -1, 0.01, 9, float("inf"), float("nan")])
def test_bad_budget(budget):
    with pytest.raises(ValueError):
        colab.Trial("quality", "T4", budget)


def test_gates_and_budget(client, monkeypatch):
    job = colab.Trial("quality", "T4", 1)
    assert job.seconds == 830
    assert colab.run_trial(colab.Trial("quality", "T4", 1, True), client=client)["state"] == "deferred"
    client.sessions = ["existing"]
    assert colab.run_trial(job, client=client)["state"] == "deferred"
    client.sessions = []
    client.active = 1
    assert colab.run_trial(job, client=client)["state"] == "deferred"
    client.active = 0
    before = colab.meter(client)
    with pytest.raises(RuntimeError, match="budget_reserve"):
        job.check(before, {**before, "balance_cu": 14.02})
    client.rate = 12
    with pytest.raises(RuntimeError, match="unexpected_account"):
        job.check(before, colab.meter(client))
    client.rate = float("nan")
    with pytest.raises(RuntimeError, match="invalid_meter"):
        colab.meter(client)
    monkeypatch.setattr(colab, "fast_egress_fuse", lambda **kw: (False, "resource limit"))
    assert colab.run_trial(job, client=client)["error"] == "egress_fuse"
    assert not any(c[0] == "stop" for c in client.commands)


def test_fixed_jobs_and_checked_receipts():
    for kind in ("smoke", "quality"):
        code = build_job(kind, "session")
        compile(code, "job.py", "exec")
        assert "drivemount" not in code and "TQUOTA" not in code and "access_token" not in code
    with pytest.raises(ValueError):
        build_job("arbitrary", "session")
    result = quality()
    assert verify_result(result, "session", "quality", "T4") == result
    with pytest.raises(ValueError):
        verify_result(result, "unknown", "quality", "T4")
    result.update(gpu="NVIDIA L4", gpu_bytes=24000000000, peak_bytes=17000000000,
                  execution="resident", dtype="bfloat16")
    result["quality"].update(batch_ms=[5] * 12, batch_residuals=[2] * 12)
    assert verify_result(result, "session", "quality", "L4") == result
    result["gpu"] = "NVIDIA L40"
    with pytest.raises(ValueError):
        verify_result(result, "session", "quality", "L4")


@pytest.mark.parametrize("path,value", [
    ("quality.depths.1.wins", 1), ("quality.depths.5.n", 95),
    ("quality.depths.10.mean_nll", float("nan")), ("quality.depths.3.losses", -1),
    ("quality.depths.1.family_hits.copy", 33), ("quality.pass_s", [1]),
    ("smoke.10.residuals", [0.0] * 9), ("smoke.10.passes", 0),
    ("smoke.1.stop", "converged"), ("layers", 24), ("peak_bytes", -1),
])
def test_mutated_result_rejected(path, value):
    result = quality()
    parent = result
    keys = path.split(".")
    for field in keys[:-1]:
        parent = parent[field]
    parent[keys[-1]] = value
    with pytest.raises(ValueError):
        verify_result(result, "session", "quality", "T4")


@pytest.mark.parametrize("mode", ["ok", "timeout", "duplicate", "other_account", "budget", "unknown"])
def test_trial_lifecycle(client, monkeypatch, mode):
    monkeypatch.setattr(colab.time, "sleep", lambda x: None)

    class Process:
        def __init__(self, args, stdout, **kwargs):
            self.returncode = None if mode == "budget" else int(mode == "timeout")
            nonce = args[args.index("-s") + 1]
            assert nonce.startswith("ouro-") and "--keep" not in args
            msg = "OURO_RESULT=" + json.dumps(smoke(nonce)) + "\n"
            raw = "[colab] Session READY\n" + msg * (2 if mode == "duplicate" else 1)
            if mode == "timeout":
                raw = "allocation timed out"
            elif mode == "other_account":
                client.email = "new@example.org"
            elif mode == "unknown":
                client.active = 1
            elif mode == "budget":
                client.rate = 20
            stdout.write((raw + "\n[redacted text] test@example.org\n[colab] Session terminated.\n").encode())

        def poll(self):
            return self.returncode

        def wait(self, timeout):
            if client.rate:
                client.active = 1
                if not any(c[0] == "stop" for c in client.commands):
                    raise subprocess.TimeoutExpired("run", 10)
                client.active = 0
                client.rate = 0
                self.returncode = 1
            return self.returncode

    monkeypatch.setattr(colab.subprocess, "Popen", Process)
    r = colab.run_trial(colab.Trial("smoke", "T4", 1), client=client)
    assert r["ok"] == (mode == "ok")
    assert "example.org" not in json.dumps(r)
    if mode in ("timeout", "other_account", "unknown"):
        assert r["state"] == "indeterminate" and not r["released"]
    if mode == "budget":
        assert r["error"] == "unexpected_account_activity"
        assert ["stop", "-s", r["session"]] in client.commands
    assert all(c == ["stop", "-s", r["session"]] for c in client.commands if c[0] == "stop")


def test_cli_requires_budget_without_contacting_google(monkeypatch, capsys):
    monkeypatch.setattr(colab, "bridge", lambda: pytest.fail("must validate before login"))
    assert cli.main(["colab", "quality", "--gpu", "T4"]) == 2
    assert not json.loads(capsys.readouterr().err)["ok"]
