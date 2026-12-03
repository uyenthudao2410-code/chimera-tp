"""JSON surface of Part XXXVII. Heavy device work is explicitly dispatched to a child."""

from __future__ import annotations


def dispatch(action, params):
    p = dict(params)
    try:
        if action == "axiom_silicon":
            from . import silicon_forge as f

            mode = p.pop("op", "caps")
            if mode == "caps":
                return dict(ok=True, **f.capabilities())
            if mode == "gpu":
                from .reactor_worker import invoke

                return invoke(**p)
            if mode == "recommend_device":
                from .reactor_worker import recommend_device

                kernel = p.pop("kernel")
                cuda_available = p.pop("cuda_available", None)
                arguments = p.pop("arguments") if "arguments" in p else p
                return recommend_device(kernel, arguments, cuda_available=cuda_available)
            if mode == "affine":
                result = f.affine_bytes(bytes.fromhex(p.pop("data_hex")), **p).hex()
            elif mode == "gf64":
                result = list(f.gf64_batch(**p))
            elif mode == "ntt":
                result = f.transform(**p)
            elif mode == "residue_add":
                result = f.residue_add(**p)
            else:
                raise ValueError("unknown numerical operation")
            return dict(ok=True, result=result)
        if action == "axiom_cbf":
            from .cbf_governor import govern

            return govern(**p)
        if action == "axiom_conformal":
            from .conformal_shield import evaluate

            return evaluate(**p)
        if action == "axiom_oram":
            from .path_oram import PathORAM

            operations = p.pop("operations")
            if len(operations) > 1024:
                raise ValueError("bounded ORAM workload required")
            store = PathORAM(**p)
            reads = []
            for item in operations:
                data = item.get("data_hex")
                value, _ = store.access(item["id"], None if data is None else bytes.fromhex(data))
                reads.append(value.hex())
            return dict(ok=True, prior_values=reads, peak_stash_blocks=store.peak_stash_blocks)
        if action == "axiom_session":
            from .session_pi import compile_protocol, check_endpoints

            return check_endpoints(**p) if "endpoints" in p else compile_protocol(**p)
        if action == "axiom_vdf":
            from .vdf_chronos import assess_soak, beacon, prove, seal, start_soak, unseal, verify

            mode = p.pop("op", "verify" if "proof" in p else "prove")
            if mode == "start_soak":
                return start_soak(**p)
            if mode == "assess_soak":
                return assess_soak(p["ticket"], p["policy_sha256"], p["proof"])
            if mode == "unseal":
                return dict(ok=True, payload_hex=unseal(p["capsule"], p["proof"]).hex())
            steps = p["steps"]
            if mode in {"prove", "seal"} and steps > 20000:
                raise ValueError("use local proof worker for more than 20000 steps")
            if mode == "seal":
                return dict(ok=True, capsule=seal(bytes.fromhex(p["payload_hex"]), steps))
            seed = bytes.fromhex(p["seed_hex"])
            if mode == "verify":
                return dict(ok=verify(seed, steps, p["proof"]))
            if mode == "beacon":
                return dict(ok=True, value=beacon(seed, p["epoch"], steps, p["proof"]))
            if mode == "prove":
                return dict(ok=True, proof=prove(seed, steps), auto_activated=False)
            raise ValueError("unknown VDF operation")
        if action == "axiom_lrc":
            from .lrc_diamond import Diamond, StripedDiamond

            groups = p.pop("groups", 6)
            k = p.pop("k", 8)
            mode = p.pop("op")
            if mode in {"encode_payload", "repair_payload_shard", "recover_payload"}:
                import hashlib

                max_json_bytes = 256 * 1024
                striped = StripedDiamond(groups, k)
                max_stripes = (max_json_bytes + striped.k - 1) // striped.k
                if mode == "encode_payload":
                    data_hex = p["data_hex"]
                    if not isinstance(data_hex, str) or len(data_hex) > 2 * max_json_bytes:
                        raise ValueError("payload exceeds 256 KiB JSON bound")
                    raw = bytes.fromhex(data_hex)
                    if len(raw) > max_json_bytes:
                        raise ValueError("payload exceeds 256 KiB JSON bound")
                    res = striped.encode_payload(raw)
                    return dict(
                        ok=True,
                        shards_hex=[s.hex() for s in res["shards"]],
                        original_len=res["original_len"],
                        stripes=res["stripes"],
                        k=res["k"],
                        n=res["n"],
                        groups=res["groups"],
                        r=res["r"],
                        distance=res["distance"],
                        min_shards=res["min_shards"],
                        payload_sha256=res["payload_sha256"],
                        shard_sha256s=res["shard_sha256s"],
                    )
                present_src = p["present_hex"] if "present_hex" in p else p["present"]
                if not isinstance(present_src, dict):
                    raise ValueError("present shards must be a mapping")
                present_hex = {int(i): h for i, h in present_src.items()}
                if mode == "repair_payload_shard":
                    def _read_shard(idx: int) -> bytes:
                        h = present_hex[idx]
                        if not isinstance(h, str) or len(h) > 2 * max_stripes:
                            raise ValueError("shard exceeds 256 KiB JSON bound")
                        blob = bytes.fromhex(h)
                        if len(blob) > max_stripes:
                            raise ValueError("shard exceeds 256 KiB JSON bound")
                        return blob

                    repaired = striped.repair_payload_shard(p["index"], _read_shard)
                    return dict(
                        ok=True,
                        index=p["index"],
                        shard_hex=repaired.hex(),
                        shard_sha256=hashlib.sha256(repaired).hexdigest(),
                    )
                original_len = p["original_len"]
                if type(original_len) is not int or not 0 <= original_len <= max_json_bytes:
                    raise ValueError("payload exceeds 256 KiB JSON bound")
                available = {}
                for idx, h in present_hex.items():
                    if not isinstance(h, str) or len(h) > 2 * max_stripes:
                        raise ValueError("shard exceeds 256 KiB JSON bound")
                    blob = bytes.fromhex(h)
                    if len(blob) > max_stripes:
                        raise ValueError("shard exceeds 256 KiB JSON bound")
                    available[idx] = blob
                recovered = striped.recover_payload(
                    available,
                    original_len=original_len,
                    payload_sha256=p["payload_sha256"],
                )
                return dict(
                    ok=True,
                    data_hex=recovered.hex(),
                    original_len=len(recovered),
                    payload_sha256=p["payload_sha256"].lower(),
                )

            code = Diamond(groups, k)
            if mode == "encode":
                return dict(ok=True, word_hex=code.encode(bytes.fromhex(p["data_hex"])).hex())
            if mode == "repair":
                present = {int(i): v for i, v in p["present"].items()}
                return dict(ok=True, shard=code.repair(p["index"], present.__getitem__))
            if mode == "recover":
                present = {int(i): v for i, v in p["present"].items()}
                return dict(ok=True, data_hex=code.recover(present).hex())
            if mode == "list_decode":
                return code.list_decode(
                    bytes.fromhex(p["word_hex"]), p["errors"], p["crc32"], max_trials=p.get("max_trials", 512)
                )
            raise ValueError("unknown LRC operation")
        if action == "axiom_concolic":
            from .concolic_prover import check

            return check(**p)
        if action == "axiom_ab":
            from .axiom_bench import benchmark

            return benchmark(**p)
        return dict(ok=False, error="unknown_axiom_operation")
    except (ValueError, KeyError, TypeError, ArithmeticError, IndexError, BufferError, SyntaxError) as exc:
        return dict(ok=False, error="invalid_axiom_request", detail=str(exc))
