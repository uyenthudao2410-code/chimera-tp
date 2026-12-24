"""Exercise the local Nano broker with an untrusted generator still disconnected.

This preflight never contacts a provider, executes generated code, writes a
candidate or reserves a live generation attempt. It verifies the exact packet
boundary and the independent test corpus in the normal restricted Node worker.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path

from chimera_tp.omega_spine.aa_holdout_gate import split_holdout_corpus
from chimera_tp.omega_spine.nano_guard import tool_denied
from chimera_tp.omega_spine.nano_tournament import _run, mutation_gate, role_session
from chimera_tp.omega_spine.precog_tournament import ShadowTournament


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def audit(project, fixture, seed):
    root = project.resolve(strict=True)
    recipe = fixture.resolve(strict=True)
    require(recipe.is_relative_to(root), "Recipe must be under the supplied project")
    runner = root / "scripts/nano-runner.mjs"
    files = [runner, recipe / "contract.json", recipe / "cases.mjs", root / "src/nano-islands.js"]
    spec = json.loads(files[1].read_bytes())
    source = (root / spec["source"]).resolve(strict=True)
    require(source.is_relative_to(root), "Source must stay in the project")
    hashes = {f: sha256(f.read_bytes()).hexdigest() for f in [*files, source]}
    contract = {key: spec[key] for key in ["signature", "behavior", "constraints"]}
    require(len(spec["candidates"]) == len(set(spec["candidates"])) == 2, "Expected two author slots")
    arena = ShadowTournament()
    closed = 0
    for role in ["tester", "author", "author"]:
        with role_session(arena, root, recipe, role) as (session, packet):
            require(session.startswith("nano-"), "Unscoped session")
            wanted = {"role": role, "contract": contract}
            if role == "tester":
                wanted["examples"] = []
            require(packet == wanted, "Unexpected prompt fields or public examples")
            for name, args in (
                ("read_file", {"path": str(source)}),
                ("read_file", {"path": str(files[2])}),
                ("chimera_xray_batch", {"repo": str(root), "ops": [{"op": "nano_projection"}]}),
                ("chimera_commit_verify", {}),
            ):
                require(tool_denied(session, name, args), "Tool leak under " + role)
                closed += 1
    require(not tool_denied("", "read_file", {}), "Leaked restriction after role scope")

    def stage(action, hidden=()):
        return _run(arena, runner, root, recipe, seed, action, hidden=hidden)

    original = stage("prepare")
    require(original["contract"]["contract"] == contract, "Signature mismatch")
    corpus = stage("tester")
    split = split_holdout_corpus(corpus["ids"])
    checked = stage("audit", split.holdout_indices)
    require(checked["baseline"] == {"count": len(corpus["ids"]) + corpus["edges"], "mismatches": 0},
            "Baseline not verified")
    require(checked["sourceSha256"] == hashes[source] and checked["testsSha256"] == hashes[files[2]],
            "Source or oracle drift")
    ids = json.dumps(corpus["ids"], separators=(",", ":")).encode()
    require(sha256(ids).hexdigest() == checked["corpusSha256"], "Corpus changed under test")
    for path, expected in hashes.items():
        require(sha256(path.read_bytes()).hexdigest() == expected, "Changed inputs")
    score = mutation_gate(checked["mutation"])
    require(score["rate"] >= 0.90 and score["ok"], "Insufficient mutation coverage")
    return {
        "scope": "local_preflight", "provider_requests": 0, "candidate_execution": False,
        "seed": seed, "symbol": spec["symbol"], "contract_sha256": hashes[files[1]],
        "source_sha256": hashes[source], "oracle_sha256": hashes[files[2]],
        "corpus_sha256": checked["corpusSha256"], "holdout_sha256": split.holdout_sha256,
        "visible": len(split.visible), "hidden": len(split.holdout), "edges": corpus["edges"],
        "baseline": checked["baseline"], "mutation": score,
        "role_scopes": 3, "blocked_probes": closed,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("project", type=Path)
    cli.add_argument("recipe", type=Path)
    cli.add_argument("--seed", type=int, default=134859)
    cli.add_argument("--output", type=Path)
    args = cli.parse_args()
    result = audit(args.project, args.recipe, args.seed)
    if args.output:
        with args.output.open("x", encoding="utf-8") as out:
            json.dump(result, out, indent=2)
            out.write("\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
