"""Compare headless AutoCAD regeneration of a disposable DWG copy with and without a GPU workload."""

import argparse
import hashlib
from contextlib import nullcontext
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not sys.flags.isolated:
    sys.path.insert(0, str(ROOT))


def decoded(data):
    encoding = "utf-16-le" if data.count(b"\0") > len(data) // 8 else "utf-8"
    return data.decode(encoding, errors="replace").replace("\0", "")


def regenerative_script(start, end, iterations):
    def literal(path):
        return json.dumps(path.as_posix(), ensure_ascii=False)

    return "\n".join([
        '(defun ch-mark (p / f) (setq f (open p "w")) (write-line "1" f) (close f))',
        '(setq ch-all (ssget "_X"))',
        '(setq ch-n (if ch-all (sslength ch-all) 0))',
        f'(ch-mark {literal(start)})',
        '(setq ch-start (getvar "MILLISECS"))',
        f'(repeat {iterations} (command "_.REGEN"))',
        '(setq ch-ms (- (getvar "MILLISECS") ch-start))',
        f'(ch-mark {literal(end)})',
        '(princ (strcat "\\nCHIMERA_DWG_RESULT=" (itoa ch-n) "," (itoa ch-ms) "\\n"))',
        '_.QUIT', '_Y', '',
    ])


def trial(executable, drawing, work, gpu, iterations, reserve):
    from chimera_tp.platform.frontier.reactor_worker import invoke
    from chimera_tp.platform.gpu_reservation import reserve_workstation_gpu

    source = work / "sample.dwg"
    shutil.copy2(drawing, source)
    profile = work / "profile"
    profile.mkdir()
    begin, end = work / "begin.flag", work / "end.flag"
    script = work / "bench.scr"
    script.write_text(regenerative_script(begin, end, iterations), encoding="utf-8")
    # DFT of a unit impulse is one at every frequency.
    job = dict(kernel="ntt", arguments=dict(rows=[[1] + [0] * 127 for _ in range(24)]))
    expected = [[1] * 128 for _ in range(24)]
    stop = threading.Event()
    completed = []
    deferred = []
    held_back = []
    warm_done = threading.Event()

    def load_gpu():
        try:
            # Prepare a real worker before the measured regeneration interval.
            warm = invoke([job])
            warm_done.set()
            if not warm.get("ok") or warm["results"][0]["value"] != expected:
                deferred.append(warm.get("reason", "warmup or oracle"))
                return
            while not begin.exists():
                if stop.wait(0.005):
                    return
            while not end.exists() and not stop.is_set():
                result = invoke([job])
                if not result.get("ok"):
                    if reserve and result.get("reason") == "workstation_gpu_reserved":
                        held_back.append(result["reason"])
                        stop.wait(0.015)
                        continue
                    deferred.append(result.get("reason", "request failed"))
                    return
                if result["results"][0]["value"] != expected:
                    deferred.append("NTT output disagreed with the oracle")
                    return
                if not end.exists():
                    completed.append(dict(pid=result["pid"], kernel_ms=result["results"][0]["kernel_ms"],
                                          foreground=result["active"].get("foreground_exe")))
                stop.wait(0.015)
        except Exception as exc:
            deferred.append(str(exc))
        finally:
            warm_done.set()

    thread = threading.Thread(target=load_gpu) if gpu else None
    if thread:
        thread.start()
    try:
        command = [str(executable), "/i", str(source), "/s", str(script), "/l", "en-US",
                   "/isolate", "ChimeraDwgCheck", str(profile)]
        if gpu and not warm_done.wait(20):
            raise RuntimeError("the numerical worker could not finish warm-up")
        with reserve_workstation_gpu() if reserve else nullcontext(False) as registered:
            if reserve and not registered:
                raise RuntimeError("could not register the local CAD workload")
            start = time.perf_counter()
            proc = subprocess.run(command, cwd=work, stdin=subprocess.DEVNULL, capture_output=True,
                                  timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
            wall = time.perf_counter() - start
    finally:
        stop.set()
        if thread:
            thread.join(timeout=20)
    text = decoded(proc.stdout) + "\n" + decoded(proc.stderr)
    marker = re.search(r"(?m)^\s*CHIMERA_DWG_RESULT=(\d+),(\d+)\s*$", text)
    valid = bool(proc.returncode == 0 and marker and int(marker[1]) and int(marker[2]) > 0)
    result = dict(mode="gpu" if gpu else "baseline", returncode=proc.returncode, wall_s=round(wall, 3),
                  entities=int(marker[1]) if marker else None, regen_ms=int(marker[2]) if marker else None,
                  completed_during_regens=completed, reservation=registered,
                  requests_held_back=len(held_back), gpu_errors=deferred, ok=valid)
    if gpu:
        expected_activity = bool(held_back and not completed) if reserve else bool(completed)
        # Confirm normal operation resumes after CAD and its worker subsequently exits.
        if expected_activity:
            idle = invoke([job], observe_idle=True)
            released = bool(idle.get("ok") and idle["results"][0]["value"] == expected
                            and not idle["idle"]["lease_active"] and idle["worker"]["exited"])
            result["idle_released"] = released
        result["ok"] = bool(valid and expected_activity and not deferred and result.get("idle_released"))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--drawing", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--regens", type=int, default=48)
    parser.add_argument("--reserve", action="store_true", help="register CAD priority during every sample")
    args = parser.parse_args()
    if os.name != "nt" or not 8 <= args.regens <= 256:
        parser.error("requires Windows and 8..256 regeneration commands per visit")
    if args.out.exists():
        parser.error("output already exists")
    source_hash = hashlib.sha256(args.drawing.read_bytes()).hexdigest()
    runs = []
    with tempfile.TemporaryDirectory(prefix="chimera-dwg-ab-") as tmp:
        for i, gpu in enumerate([False, True, True, False, True, False, False, True]):
            work = Path(tmp) / str(i)
            work.mkdir()
            runs.append(trial(args.exe.resolve(), args.drawing.resolve(), work, gpu, args.regens, args.reserve))
    source_unchanged = hashlib.sha256(args.drawing.read_bytes()).hexdigest() == source_hash
    ok = source_unchanged and len({r["entities"] for r in runs}) == 1 and all(r["ok"] for r in runs)
    import chimera_tp

    result = dict(ok=ok, utc=datetime.now(timezone.utc).isoformat(), source=args.drawing.name,
                  tested_package=str(Path(chimera_tp.__file__).resolve()),
                  source_sha256=source_hash, source_unchanged=source_unchanged, regens_per_visit=args.regens,
                  headless=True, workstation_reservation=args.reserve, samples=runs)
    if ok:
        median = {mode: statistics.median(r["regen_ms"] for r in runs if r["mode"] == mode)
                  for mode in ("baseline", "gpu")}
        result.update(median_batch_ms=median, delta_percent=(median["gpu"] / median["baseline"] - 1) * 100)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write("\n")
    print({k: v for k, v in result.items() if k != "samples"})
    for r in runs:
        print(r["mode"], r["regen_ms"], len(r["completed_during_regens"]),
              r["requests_held_back"], r["gpu_errors"])
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
