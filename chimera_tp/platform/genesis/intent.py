"""Version 1 intent, capability constraints and deterministic Pareto routing."""

from __future__ import annotations

import re
import threading
import time

from . import Rejected, digest, fields, hex_id, integer, label, number
from .workers import WorkerGroup

NUMERIC = {"vram_gb": "vram_gb", "cpu_threads": "cpu_threads", "free_ram_gb": "free_ram_gb",
           "cpu_score": "cpu_score"}
CATEGORIES = {"os", "arch", "net", "gpu_tier", "disk_tier", "power"}
SHORT = {"vram": ("vram_gb", "GB"), "cpu": ("cpu_threads", "T"), "ram": ("free_ram_gb", "GB")}


def constraints(raw):
    if isinstance(raw, list):
        expanded = {}
        for item in raw:
            if not isinstance(item, str):
                raise Rejected("invalid_needs")
            m = re.fullmatch(r"(cpu|ram|vram)>=(\d+(?:\.\d+)?)(GB|T)", item)
            if m and m[3] == SHORT[m[1]][1]:
                k = SHORT[m[1]][0]
                expanded[k] = max(expanded.get(k, 0), float(m[2]))
            elif ":" in item:
                k, v = item.split(":", 1)
                if k == "tools":
                    expanded.setdefault(k, []).append(v)
                elif k in CATEGORIES and k not in expanded:
                    expanded[k] = v
                else:
                    raise Rejected("unknown_or_duplicate_constraint")
            else:
                raise Rejected("unknown_constraint")
        raw = expanded
    fields(raw, (), set(NUMERIC) | CATEGORIES | {"tools"})
    for k, v in raw.items():
        if k in NUMERIC:
            number(v, 0, 10**7, k)
        elif k == "tools":
            if not isinstance(v, list) or len(v) > 32:
                raise Rejected("invalid_tools")
            for tool in v:
                label(tool)
        else:
            label(v)
    return dict(raw)


def contract(obj):
    fields(obj, ("needs", "privacy", "disruption_budget", "io_cas", "verifier"), ("cell", "project"))
    io = fields(obj["io_cas"], ("inputs",), ("cell", "project"))
    for key in ("cell", "project"):
        if key in io and key in obj and io[key] != obj[key]:
            raise Rejected("conflicting_" + key)
    cell = hex_id(io.get("cell", obj.get("cell")))
    privacy = obj["privacy"]
    if privacy not in ("local_only", "personal_mesh", "zk_sandbox"):
        raise Rejected("unknown_privacy")
    project = label(io.get("project", obj.get("project", "personal")))
    budget = fields(obj["disruption_budget"], (), ("max_cpu_pct", "min_free_ram_gb", "min_idle_s",
                                                  "allow_battery", "fuel", "memory_mib", "wall_ms", "max_temp_c"))
    budget = {"max_cpu_pct": 85, "min_free_ram_gb": 0.5, "min_idle_s": 0, "allow_battery": False,
              "fuel": 2000000, "memory_mib": 8, "wall_ms": 5000, **budget}
    number(budget["max_cpu_pct"], 0, 100, "max_cpu_pct")
    number(budget["min_free_ram_gb"], 0, 65536, "min_free_ram_gb")
    integer(budget["min_idle_s"], 0, 7 * 86400, "min_idle_s")
    integer(budget["fuel"], 1000, 10_000_000, "fuel")
    integer(budget["memory_mib"], 1, 32, "memory_mib")
    integer(budget["wall_ms"], 100, 15000, "wall_ms")
    if "max_temp_c" in budget:
        number(budget["max_temp_c"], 0, 105, "max_temp_c")
    if type(budget["allow_battery"]) is not bool:
        raise Rejected("invalid_allow_battery")
    inputs = io["inputs"]
    if not isinstance(inputs, list) or not 1 <= len(inputs) <= 32:
        raise Rejected("expected_1_to_32_independent_cas_inputs")
    inputs = [hex_id(v) for v in inputs]
    check = obj["verifier"]
    if isinstance(check, dict) and "cell" in check:
        fields(check, ("cell",))
        hex_id(check["cell"])
    else:
        hashes = fields(check, ("blake2s",))["blake2s"]
        if not isinstance(hashes, list) or len(hashes) != len(inputs):
            raise Rejected("expected_one_verifier_per_shard")
        for value in hashes:
            hex_id(value)
    return {**obj, "cell": cell, "privacy": privacy, "project": project, "io_cas": {"inputs": inputs},
            "needs": constraints(obj["needs"]), "disruption_budget": budget}


def capable(t, needs, budget):
    for k, v in needs.items():
        if k in NUMERIC and (t.get(k) is None or t[k] < v):
            return False
        if k in CATEGORIES and t.get(k) != v:
            return False
        if k == "tools" and not set(v).issubset(t.get(k, ())):
            return False
    if "max_temp_c" in budget and (t.get("temp_c") is None or t["temp_c"] >= budget["max_temp_c"]):
        return False
    idle = budget["min_idle_s"]
    return (t.get("sandbox") is True and t.get("cpu_pct") is not None and t["cpu_pct"] <= budget["max_cpu_pct"]
            and t.get("free_ram_gb", 0) >= max(budget["min_free_ram_gb"], budget["memory_mib"] / 1024)
            and (not idle or (t.get("idle_s") is not None and t["idle_s"] >= idle))
            and (t.get("power") != "battery" or budget["allow_battery"]))


def ranked(intent, rows):
    needs, budget = intent["needs"], intent["disruption_budget"]
    bids = []
    for n in rows:
        if not n["online"] or not capable(n["tensor"], needs, budget):
            continue
        if not n["local"]:
            if intent["privacy"] == "local_only" or n["ring"] == 3:
                continue
            if n["ring"] == 2 and (intent["privacy"] != "zk_sandbox" or
                    intent["project"] != n["project"] or not n.get("grant")):
                continue
            if n["ring"] == 2:
                g = n["grant"]["body"]
                if g["memory_mib"] < budget["memory_mib"] or g["fuel"] < budget["fuel"]:
                    continue
        t = n["tensor"]
        # Minimize RTT and interference, maximize currently available compute and RAM.
        cost = (n["rtt_ms"], t["cpu_pct"], -t["cpu_score"], -t["free_ram_gb"])
        bids.append((cost, n))
    bids.sort(key=lambda item: (item[0], item[1]["id"]))
    frontier, rest = [], []
    for cost, n in bids:
        # Lexicographic order already enforces the first dimension for previous bids.
        if any(p != cost and p[1] <= cost[1] and p[2] <= cost[2] and p[3] <= cost[3]
               for p, _ in frontier):
            rest.append(n)
        else:
            frontier.append((cost, n))
    return [n for _, n in frontier] + rest, len(frontier)


def submit(service, params):
    spec = contract(params)
    project, cell = spec["project"], spec["cell"]
    sources = spec["io_cas"]["inputs"]
    service.cells.verify_cell(project, service.cells.read(project, cell))
    for dg in {*sources, *([spec["verifier"]["cell"]] if "cell" in spec["verifier"] else [])}:
        service.cells.read(project, dg)
    rows = service.rows()
    start = time.perf_counter_ns()
    order, frontier = ranked(spec, rows)
    us = (time.perf_counter_ns() - start) / 1000
    if not order:
        raise Rejected("no_admissible_node", 409)
    slots = {n["id"]: threading.Lock() for n in order}
    budget = spec["disruption_budget"]

    def shard(index):
        failures = []
        offset = index % min(5, len(order))
        for node in order[offset:] + order[:offset]:
            try:
                started = time.perf_counter()
                with slots[node["id"]]:
                    out, fuel = service.execute_on(node, spec, index)
                dg = digest(out)
                if "cell" in spec["verifier"]:
                    verified, _ = service.cells.run(project, spec["verifier"]["cell"], None, budget,
                                                    input_bytes=out)
                    valid = verified == b"\x01"
                else:
                    valid = dg == spec["verifier"]["blake2s"][index]
                if not valid:
                    raise Rejected("output_verification_failed", 422)
                service.cells.put(project, out)
                elapsed = (time.perf_counter() - started) * 1000
                service.observe_intent(cell, sources[index], elapsed, len(out))
                return {"input": sources[index], "output": dg, "node": node["id"], "verified": True,
                        "fuel_used": fuel, "elapsed_ms": round(elapsed, 3), "attempts": failures}
            except Rejected as exc:
                failures.append({"node": node["id"], "error": str(exc)})
                service.observe_intent(cell, sources[index], 0, 0, str(exc))
        return {"input": sources[index], "verified": False, "attempts": failures}

    count = min(5, len(order), len(sources))
    if count == 1:
        results = [shard(i) for i in range(len(sources))]
    else:
        pool = WorkerGroup(count, "genesis-shard")
        try:
            tasks = [pool.submit(shard, i) for i in range(len(sources))]
            results = [task.result() for task in tasks]
        finally:
            pool.close()
    return {"ok": all(item["verified"] for item in results), "shards": results,
            "auction_us": round(us, 1), "pareto_frontier": frontier, "eligible": len(order)}
