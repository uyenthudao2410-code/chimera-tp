"""Prepare a closed, reproducible job. Only audited Python files leave this host."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import zlib
from pathlib import Path

from .cloud_trial import MODEL, REV, prompts

SOURCE_REVISION = "cbc0bf67448540050bbf48fada0d87b25bc0ad9c"
UPSTREAM = {
    "configuration.py": "5c72aba4a9320642fb6fe9331c1d36078a46b987ce762e2f45da7b6832934c46",
    "modeling.py": "b87a21065f389872e08bf5082283310c8a2b092e91eb0dc632f0bfdc073054b0",
    "__init__.py": "81f711acb67a27681537fa69b9d9c28fea557edd0902785533890a993d8e1cb8",
}
AUDITED = {
    "recurrence.py": "5d43be09a7ec6a8f561e9d645b71ab2453c9dd3125c88ba165b72ccef09d69fb",
    "cloud_trial.py": "0bc3907c5d7c2b33c352f86b160fe43318f6d2c05bbc408d521c38812aa1e7ab",
    "streamed.py": "8a634a14af94bfd0becefe163a5b666f312c349f6f85cdb70ae8c80b5beb1afa",
}


def build_job(kind, nonce):
    if kind not in ("smoke", "quality"):
        raise ValueError("unsupported job")
    modules = {}
    for name, digest in AUDITED.items():
        raw = Path(__file__).with_name(name).read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError(f"unexpected module digest for {name}")
        modules[name] = base64.b64encode(zlib.compress(raw)).decode("ascii")
    job = {"modules": modules, "kind": kind, "nonce": nonce,
           "revision": SOURCE_REVISION, "source": UPSTREAM}
    return "JOB = " + repr(job) + "\n" + BOOTSTRAP


# Run inside an isolated child, so Colab's pre-imported transformers cannot override
# the requested version. Downloads are public. Do not mount Drive or forward logins.
BOOTSTRAP = r"""
import base64, hashlib, json, os, pathlib, re, subprocess, sys, tempfile, urllib.request, zlib

with tempfile.TemporaryDirectory(prefix="ouro-test-") as folder:
    root = pathlib.Path(folder)
    print("OURO_PROGRESS=starting", flush=True)
    for name, content in JOB["modules"].items():
        (root/name).write_bytes(zlib.decompress(base64.b64decode(content)))
    lib = root / "lastkv" / "llm"
    lib.mkdir(parents=True)
    for name, expected in JOB["source"].items():
        url = ("https://raw.githubusercontent.com/Zefan-Cai/LastKV/" + JOB["revision"]
               + "/llm/src/lastkv/llm/" + name)
        with urllib.request.urlopen(url, timeout=30) as response:
            content = response.read(100000).replace(b"\r\n", b"\n")
        if hashlib.sha256(content).hexdigest() != expected:
            raise ValueError("upstream checksum mismatch")
        (lib/name).write_bytes(content)
    print("OURO_PROGRESS=upstream_verified", flush=True)
    install = subprocess.run([
        sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
        "--quiet", "--no-deps", "--only-binary=:all:", "--target", folder,
        "transformers==4.57.6", "tokenizers==0.22.2", "huggingface-hub==0.36.0",
        "safetensors==0.7.0", "regex", "filelock", "tqdm", "packaging", "pyyaml",
    ], cwd=folder, capture_output=True, timeout=120)
    if install.returncode:
        raise RuntimeError("isolated_library_install_failed")
    print("OURO_PROGRESS=libraries_ready", flush=True)
    source = '''
import json, sys, cloud_trial
out = cloud_trial.run(sys.argv[1])
out["nonce"] = sys.argv[2]
print("OURO_RESULT=" + json.dumps(out, allow_nan=False, separators=(",", ":")), flush=True)
'''
    env = dict(os.environ, HF_HUB_OFFLINE="1", HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
               HF_HUB_DISABLE_TELEMETRY="1", TOKENIZERS_PARALLELISM="false", USE_TF="0",
               USE_FLAX="0", OPENBLAS_NUM_THREADS="1")
    env.pop("HF_TOKEN", None)
    with subprocess.Popen([sys.executable, "-u", "-c", source, JOB["kind"], JOB["nonce"]],
                          cwd=folder, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, errors="replace") as proc:
        for line in proc.stdout:
            if line.startswith(("OURO_", "RuntimeError:", "ImportError:", "ValueError:", "ModuleNotFoundError:")):
                print(line.rstrip(), flush=True)
    if proc.returncode:
        raise RuntimeError("colab_workload_failed")
"""


def _number(value, *, strictly_positive=False):
    return (type(value) in (float, int) and math.isfinite(value)
            and (value > 0 if strictly_positive else value >= 0))


def verify_result(result, nonce, kind, gpu):
    if (kind not in ("smoke", "quality") or gpu not in ("L4", "T4", "A100")
            or result.get("nonce") != nonce or result.get("kind") != kind
            or not re.search(rf"\b{gpu}\b", result["gpu"].upper())
            or result["transformers"] != "4.57.6" or not result["torch"]
            or type(result["gpu_bytes"]) is not int or result["gpu_bytes"] <= 0):
        raise ValueError("wrong runtime or receipt identity")
    if set(result["smoke"]) != {"1", "10"}:
        raise ValueError("missing smoke samples")
    for k, row in result["smoke"].items():
        passes = row["passes"]
        residuals = row["residuals"]
        if (row["output_tokens"] != 0 or type(passes) is not int or not 1 <= passes <= int(k)
                or row["layer_calls"] != passes * 24 or row["retained_bytes"] != 8192
                or not _number(row["median_ms"], strictly_positive=True)
                or not 8192 <= row["peak_bytes"] <= result["gpu_bytes"]
                or len(residuals) != passes - 1 or not all(map(_number, residuals))
                or any(x <= 1e-5 for x in residuals[:-1])):
            raise ValueError("invalid replay results")
        expected = "single" if k == "1" else "limit"
        if residuals and residuals[-1] <= 1e-5:
            expected = "converged"
        if row["stop"] != expected or (expected == "limit" and passes != int(k)):
            raise ValueError("unexpected replay stop")
    if kind == "quality":
        if (result["model"] != MODEL or result["revision"] != REV or result["validated_files"] != 7
                or result["parameters"] != 8030269952 or result["layers"] != 32):
            raise ValueError("unexpected checkpoint")
        quality = result["quality"]
        corpus = hashlib.sha256(json.dumps(list(prompts())).encode()).hexdigest()
        depths = quality["depths"]
        if quality["corpus_sha256"] != corpus or set(depths) != {"1", "3", "5", "10"}:
            raise ValueError("unexpected workload")
        if gpu == "T4":
            times, residuals = quality["pass_s"], quality["residuals"]
            if (result["dtype"] != "float16" or result["execution"] != "streamed"
                    or len(times) != 10 or len(residuals) != 9):
                raise ValueError("incomplete streamed comparison")
        else:
            times, residuals = quality["batch_ms"], quality["batch_residuals"]
            if (result["dtype"] != "bfloat16" or result["execution"] != "resident"
                    or not 12 <= len(times) <= 96 or len(residuals) != len(times)
                    or result["peak_bytes"] < 2 * result["parameters"]):
                raise ValueError("incomplete resident comparison")
        if (quality["alpha"] != 0.2 or not all(map(_number, residuals))
                or quality["metric"] != "next_token_full_vocabulary_top1_and_nll"
                or not all(_number(t, strictly_positive=True) for t in times)
                or not 0 < result["peak_bytes"] <= result["gpu_bytes"]):
            raise ValueError("unexpected measurements")
        base = depths["1"]["correct"]
        for depth, entry in depths.items():
            hits = entry["family_hits"]
            wins, losses = entry["wins"], entry["losses"]
            if (entry["n"] != 96 or not _number(entry["mean_nll"])
                    or type(entry["correct"]) is not int or not 0 <= entry["correct"] <= 96
                    or type(wins) is not int or type(losses) is not int
                    or not 0 <= losses <= base or not 0 <= wins <= 96 - base
                    or (depth == "1" and (wins or losses))
                    or base + wins - losses != entry["correct"]
                    or set(hits) != {"copy", "lookup", "addition"}
                    or any(type(h) is not int or not 0 <= h <= 32 for h in hits.values())
                    or sum(hits.values()) != entry["correct"]):
                raise ValueError("invalid paired score")
    json.dumps(result, allow_nan=False)
    return result
