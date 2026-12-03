"""One metered T4 experiment, with an exclusive local session, deadline and verified output."""

import argparse
import base64
import gzip
import hashlib
import io
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from chimera_tp.platform.colab_cli_bridge import parse_usage_text
from chimera_tp.platform.frontier.tala_cerebellum import REVISION


def pack(upstream):
    """Only the training harness and pinned public model code leave the computer."""
    archive = subprocess.check_output(["git", "-C", str(upstream), "archive", "--format=zip",
                                       REVISION, "tala"])
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(archive)) as src, zipfile.ZipFile(
            output, "w", compression=zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            if name.startswith("tala/") and name.endswith(".py"):
                dst.writestr(name, src.read(name))
        for name in ("chimera_tp/__init__.py", "chimera_tp/platform/__init__.py",
                     "chimera_tp/platform/frontier/__init__.py"):
            dst.writestr(name, "")
        for name in ("scripts/tala_model_lab.py", "chimera_tp/platform/frontier/tala_cerebellum.py",
                     "chimera_tp/platform/frontier/conformal_shield.py", "chimera_tp/platform/frontier/tala_int4.py",
                     "chimera_tp/platform/frontier/tala_optional.py"):
            dst.writestr(name, (ROOT / name).read_bytes())
    return base64.b64encode(output.getvalue()).decode("ascii")


def job_source(bundle):
    return f"""
import base64, gzip, hashlib, io, json, os, pathlib, subprocess, sys, tempfile, zipfile
with tempfile.TemporaryDirectory() as trial:
    root = pathlib.Path(trial)
    with zipfile.ZipFile(io.BytesIO(base64.b64decode({bundle!r}))) as modules:
        modules.extractall(root)
    head = root / 'head.json'
    result = subprocess.run([sys.executable, str(root / 'scripts/tala_model_lab.py'),
                             '--upstream', str(root), '--profile', 'paper', '--device', 'cuda',
                             '--test-count', '32', '--output', str(head)],
                            cwd=root, text=True, capture_output=True, timeout=150)
    if result.returncode:
        raise RuntimeError(result.stderr[-2200:])
    value = json.loads(result.stdout.strip().splitlines()[-1])
    print('TALA_RESULT=' + json.dumps(value, allow_nan=False))
    data = head.read_bytes()
    compact = base64.b64encode(gzip.compress(data)).decode()
    print('TALA_SHA=' + hashlib.sha256(data).hexdigest())
    for i in range(0, len(compact), 1024):
        print('TALA_PART=' + compact[i:i+1024])
"""


def handoff_code(path):
    """Send a Linux-forwarded stage. Colab independently constructs the agreed synthetic Base."""
    evidence = json.loads(path.read_text(encoding="utf-8"))
    forwarded = evidence["forward"]
    if (evidence.get("peer") != "svhome" or evidence.get("status") != "verified"
            or forwarded.get("forwarded_by") != "svhome"
            or evidence["sha256"] != forwarded["manifest"]["target"]):
        raise ValueError("a verified svhome forwarding receipt is required")
    implementation = (ROOT / "chimera_tp/platform/frontier/tala_delta.py").read_bytes()
    encoded = base64.b64encode(implementation).decode()
    data = json.dumps(forwarded["wire"], sort_keys=True, separators=(",", ":"))
    expected = evidence["sha256"]
    return f"""
import base64, hashlib, json, os, pathlib, platform, random, sys, tempfile
with tempfile.TemporaryDirectory() as tmp:
    pathlib.Path(tmp, 'tala_delta.py').write_bytes(base64.b64decode({encoded!r}))
    sys.path.insert(0, tmp)
    import tala_delta
    base = random.Random(7892).randbytes(32768)
    wire = json.loads({data!r})
    result = tala_delta.restore(base, base64.b64decode(wire['packet']), generation=3,
                                target_sha256={expected!r})
    full = base[:17000] + b"round three" + base[17003:]
    assert result == full
    receipt = dict(os=platform.system(), processor=platform.machine(), forwarded_by='svhome',
                   generation=3, bytes=len(result), sha256=hashlib.sha256(result).hexdigest(),
                   stage_envelope_bytes=len({data!r}.encode()), base_setup='shared synthetic seed')
    print('TALA_RESULT=' + json.dumps(receipt))
"""


def usage(cli):
    raw = subprocess.check_output([cli, "usage"], timeout=12, text=True, errors="replace")
    value = parse_usage_text(raw)
    if any(value.get(k) is None for k in ("balance_cu", "active_assignments", "usage_rate_hr")):
        raise RuntimeError("could not meter Colab")
    return value


def experiment(upstream, head, max_cu, *, handoff=None):
    if not math.isfinite(max_cu) or not 0 < max_cu <= 1:
        raise ValueError("this trial supports an explicitly approved budget of at most 1 CU")
    cli = shutil.which("colab")
    if not cli:
        raise ValueError("Colab CLI required")
    if handoff:
        if head or upstream:
            raise ValueError("handoff mode accepts only a receipt from the Linux receiver")
        program_source, profile, rate_limit = handoff_code(handoff), "CPU", 1
    else:
        if not upstream or not head or head.exists():
            raise ValueError("upstream checkout and a new output checkpoint are required")
        program_source, profile, rate_limit = job_source(pack(upstream)), "T4", 12
    start_usage = usage(cli)
    balance = start_usage["balance_cu"]
    if start_usage["active_assignments"] or balance < max_cu:
        raise RuntimeError("trial requires an idle account and sufficient balance")
    session = "tala-" + uuid.uuid4().hex[:12]
    receipt = dict(session=session, approved_cu=max_cu, before=start_usage, profile=profile,
                   dataset="generated integer sequences only", source_revision=REVISION)
    # Conservative admission and shutdown margin. The provider exposes an
    # account meter, not a per-session spending cap. Recheck it while running.
    deadline_s = min(80 if handoff else 210, int(max_cu * 3600 / rate_limit) - 50)
    if deadline_s < 35:
        raise ValueError("budget too small for allocation and confirmed shutdown")
    with tempfile.TemporaryDirectory() as tmp:
        program, log = Path(tmp) / "experiment.py", Path(tmp) / "log.txt"
        program.write_text(program_source, encoding="utf-8")
        started = time.monotonic()
        with log.open("wb") as capture:
            gpu = [] if handoff else ["--gpu", "T4"]
            proc = subprocess.Popen([cli, "run", "--session", session, *gpu,
                                     "--timeout", "170", str(program)], stdout=capture, stderr=capture)
            try:
                while proc.poll() is None:
                    elapsed = time.monotonic() - started
                    if elapsed > deadline_s:
                        raise TimeoutError("trial wall deadline reached")
                    if elapsed > 6:
                        meter = usage(cli)
                        rate = meter["usage_rate_hr"]
                        spent = max(0.0, balance - meter["balance_cu"])
                        if (meter["active_assignments"] > 1 or rate > rate_limit or
                                spent + rate * 50 / 3600 >= max_cu):
                            raise RuntimeError("Colab meter guard stopped the trial")
                    try:
                        proc.wait(timeout=6)
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                if proc.poll() is None:
                    # Release only the assignment created by this command.
                    subprocess.run([cli, "stop", "-s", session], timeout=30, capture_output=True)
                    try:
                        proc.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        proc.terminate()
                        proc.wait(timeout=8)
        receipt["after"] = usage(cli)
        receipt["meter_delta_cu"] = round(balance - receipt["after"]["balance_cu"], 2)
        receipt["elapsed_s"] = round(time.monotonic() - started, 3)
        if receipt["after"]["active_assignments"]:
            raise RuntimeError("session release not confirmed")
        raw = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", log.read_text(encoding="utf-8", errors="replace"))
        matches = re.findall(r"TALA_RESULT=(\{[^\r\n]+\})", raw)
        digest = re.search(r"TALA_SHA=([0-9a-f]{64})", raw)
        if proc.returncode or not matches or (not handoff and not digest):
            tail = raw[-2200:].replace(str(Path.home()), "[home]")
            raise RuntimeError(f"Colab experiment failed, exit {proc.returncode}: {tail}")
        if handoff:
            result = json.loads(matches[-1])
            if result["sha256"] != json.loads(handoff.read_text(encoding="utf-8"))["sha256"]:
                raise ValueError("third-hop digest mismatch")
            receipt["handoff"] = result
            return receipt
        packed = "".join(re.findall(r"TALA_PART=([A-Za-z0-9+/=]+)", raw))
        data = gzip.decompress(base64.b64decode(packed, validate=True))
        if hashlib.sha256(data).hexdigest() != digest[1]:
            raise ValueError("downloaded checkpoint failed SHA-256")
        receipt["model"] = json.loads(matches[-1])
        model = json.loads(data)
        if model["revision"] != REVISION or model["profile"] != "paper":
            raise ValueError("unexpected Colab model")
        receipt["checkpoint_file_sha256"] = digest[1]
        with head.open("xb") as output:
            output.write(data)
    return receipt


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--upstream", type=Path)
    p.add_argument("--output", type=Path)
    p.add_argument("--handoff", type=Path)
    p.add_argument("--max-cu", required=True, type=float)
    p.add_argument("--receipt", type=Path)
    args = p.parse_args()
    if args.receipt and args.receipt.exists():
        p.error("receipt must be a new path")
    result = experiment(args.upstream, args.output, args.max_cu, handoff=args.handoff)
    if args.receipt:
        with args.receipt.open("x", encoding="utf-8") as out:
            json.dump(result, out, ensure_ascii=False, indent=2, allow_nan=False)
    print(json.dumps(result, allow_nan=False))
