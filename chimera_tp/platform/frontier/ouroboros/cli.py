"""CHIMERA Ouroboros CLI. Compute workers run only on explicit request."""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import ExitStack, closing
from pathlib import Path

from . import status


def _fleet(args):
    from ...aeon_dynamo import NixlSignalRing
    from ...mnemosyne import AkashicRawStore
    from ...noosphere_organism import GlobalWorkspaceCortex
    from .fleet import Fleet
    from .policy import Plan, read_policy

    with ExitStack() as stack:
        directory = args.store
        if args.task == "seal":
            ring = stack.enter_context(closing(NixlSignalRing(directory / "hints.bin")))
            workspace = GlobalWorkspaceCortex(store_path=directory / "workspace.json")
            fleet = Fleet(directory, ring=ring, workspace=workspace)
            receipt = fleet.seal(
                args.repo, args.files, decision=args.decision.read_text(encoding="utf-8"),
                environment=args.environment, lease=args.lease, previous=args.previous,
                diff=args.diff.read_text(encoding="utf-8") if args.diff else "",
            )
            return {"ok": bool(receipt["notice"]["ok"]), **receipt}
        if args.task == "attend":
            observation = read_policy(args.ring)
            raw = directory / "raw.sqlite"
            sink = stack.enter_context(closing(AkashicRawStore(db_path=raw))) if raw.is_file() else None
            view = Fleet(directory, akashic=sink).attend(args.digest, args.repo, Plan(**observation["plan"]))
            view["vsa_bits"] = len(view.pop("vsa")) * 8
            return {"ok": True, "policy": observation, **view}

        akashic = stack.enter_context(closing(AkashicRawStore(db_path=directory / "raw.sqlite")))
        receipt = Fleet(directory, akashic=akashic).feedback(
            args.digest, assumption=args.assumption, observed=args.observed,
            patch=args.patch, evidence=args.evidence.read_bytes(),
        )
        return {"ok": True, **receipt}


def _dispatch(args):
    if args.task == "status":
        return status()
    if args.task == "policy":
        from .policy import read_policy
        return read_policy(args.ring, pressure=args.pressure, surprise=args.surprise,
                           idle_s=args.idle_s, peer_temp_c=args.peer_temp_c)
    if args.task == "colab":
        from .colab import Trial, probe, run_trial

        if args.job == "status":
            observation = probe()
            if args.require_tquota and not observation["tquota"].get("matched_enabled"):
                return {**observation, "ok": False, "error": "tquota_identity_not_enabled"}
            return observation
        return run_trial(Trial(args.job, args.gpu, args.max_cu, require_tquota=args.require_tquota))
    if args.task == "shadow":
        from .shadow import measure
        return measure(args.repo, args.files, repeats=args.pairs, ring=args.ring,
                       decision=args.decision.read_text(encoding="utf-8"))
    if args.task == "verify":
        from .shadow import verify
        with args.receipt.open("rb") as stream:
            data = stream.read(65537)
        if len(data) > 65536:
            raise ValueError("oversized shadow receipt")
        return verify(json.loads(data), args.verify_key)
    if args.task == "quality":
        from .streamed import quality

        def progress(depth, elapsed):
            print(f"LastKV 8B pass {depth}/10 in {elapsed:.2f}s", file=sys.stderr, flush=True)

        return quality(args.checkpoint, progress=progress)
    if args.task == "bench":
        from .lab import benchmark
        return benchmark(args.repeats)
    if args.task == "upstream":
        from .upstream import benchmark
        return benchmark(device=args.device, checkpoint=args.checkpoint,
                         token_ids=args.ids, repeats=args.repeats, ring=args.ring, budget_ms=args.budget_ms)
    return _fleet(args)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="chimera-tp ouroboros", description=__doc__)
    subs = parser.add_subparsers(dest="task", required=True)
    subs.add_parser("status", help="Show supported commands, evidence stages and deployment limits")
    shadow = subs.add_parser("shadow", help="Measure and sign a local Fleet and LastPage A/B run")
    shadow.add_argument("--repo", type=Path, default=Path.cwd())
    shadow.add_argument("--decision", type=Path, required=True)
    shadow.add_argument("--pairs", type=int, default=11)
    shadow.add_argument("--ring", type=Path)
    shadow.add_argument("--output", type=Path, required=True)
    shadow.add_argument("files", nargs="+")
    verify = subs.add_parser("verify", help="Verify a signed Shadow receipt with a pinned Ed25519 key")
    verify.add_argument("receipt", type=Path)
    verify.add_argument("--verify-key", required=True, help="Trusted hex public key from outside the receipt")
    policy = subs.add_parser("policy", help="Read and validate one ENDO snapshot")
    policy.add_argument("--ring", type=Path)
    policy.add_argument("--pressure", action="store_true")
    policy.add_argument("--idle-s", type=float, default=0)
    policy.add_argument("--surprise", type=float, default=0)
    policy.add_argument("--peer-temp-c", type=float)
    quality = subs.add_parser("quality", help="Evaluate 96 cases on a pinned local 8B model, layer by layer")
    quality.add_argument("--checkpoint", type=Path, required=True)
    quality.add_argument("--output", type=Path)
    lab = subs.add_parser("bench", help="Run all seven offline experiments")
    model = subs.add_parser("upstream", help="Run the pinned LastKV worker on local weights")
    model.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    model.add_argument("--checkpoint", type=Path, help="Local safetensors directory")
    model.add_argument("--ring", type=Path, help="Use one ENDO snapshot to bound replay")
    model.add_argument("--budget-ms", type=float, help="Soft deadline per replay, checked between passes")
    model.add_argument("--ids", nargs="+", type=int, help="One unpadded chunk of integer token IDs")
    cloud = subs.add_parser("colab", help="Check Colab identity and usage or run one metered trial")
    cloud.add_argument("job", choices=("status", "smoke", "quality"), nargs="?", default="status")
    cloud.add_argument("--gpu", choices=("T4", "L4", "A100"), default="T4")
    cloud.add_argument("--max-cu", type=float, help="Required for paid runs, monitored budget including teardown")
    cloud.add_argument("--require-tquota", action="store_true",
                       help="Run only when the authenticated Colab account is enabled in local Tquota")
    cloud.add_argument("--output", type=Path, help="Create a new local receipt")
    for cmd in (lab, model):
        cmd.add_argument("--repeats", type=int, default=5)
        cmd.add_argument("--output", type=Path, help="Save a new JSON receipt, refusing overwrite")

    seal = subs.add_parser("seal", help="Seal a decision and file invariants in a private store")
    attend = subs.add_parser("attend", help="Read an LKV0 contract and check the current workspace")
    feedback = subs.add_parser("feedback", help="Record one short correction in local Mnemosyne")
    for cmd in (seal, attend, feedback):
        cmd.add_argument("--store", type=Path, required=True)
    for cmd in (seal, attend):
        cmd.add_argument("--repo", type=Path, default=Path.cwd())
    for cmd in (attend, feedback):
        cmd.add_argument("digest")
    seal.add_argument("--decision", required=True, type=Path)
    seal.add_argument("--lease", required=True)
    seal.add_argument("--environment", required=True)
    seal.add_argument("--previous")
    seal.add_argument("--diff", type=Path)
    seal.add_argument("files", nargs="+")
    attend.add_argument("--ring", type=Path)
    feedback.add_argument("--assumption", required=True)
    feedback.add_argument("--observed", required=True)
    feedback.add_argument("--patch", required=True)
    feedback.add_argument("--evidence", type=Path, required=True)

    args = parser.parse_args(argv)
    try:
        if getattr(args, "output", None):
            if args.output.exists():
                raise FileExistsError(f"receipt already exists: {args.output}")
            if not args.output.parent.is_dir():
                raise FileNotFoundError("receipt directory does not exist")
        result = _dispatch(args)
        payload = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
        if getattr(args, "output", None):
            with args.output.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(payload + "\n")
    except (ValueError, OSError, RuntimeError, ImportError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2
    try:
        print(payload)
    except UnicodeEncodeError:
        print(json.dumps(result, ensure_ascii=True, allow_nan=False, indent=2))
    return 0 if result["ok"] else 1
