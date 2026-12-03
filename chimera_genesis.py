"""GENESIS console entry and Linux hardware sampling before loading the anchor package tree."""

from __future__ import annotations

import os
import sys
import time

TOOLS = {"autocad": ("accoreconsole", "acad"), "docker": ("docker",), "node": ("node",),
         "rust": ("rustc",), "ffmpeg": ("ffmpeg",), "python": ("python3", "python")}


def cpu_score():
    try:
        from _blake2 import blake2s
    except ImportError:
        from hashlib import blake2s
    block = bytes(128 * 1024)
    start = time.perf_counter_ns()
    for _ in range(4):
        blake2s(block).digest()
    return round(0.5e9 / max(1, time.perf_counter_ns() - start), 1)


def _text(path):
    with open(path, encoding="ascii") as stream:
        return stream.read(65536)


def _names(path):
    try:
        return os.listdir(path)
    except OSError:
        return ()


def memory_gib():
    try:
        values = {}
        for line in _text("/proc/meminfo").splitlines():
            name, _, rest = line.partition(":")
            if name in ("MemAvailable", "MemTotal"):
                values[name] = round(int(rest.split()[0]) / 2**20, 2)
        return values["MemAvailable"], values["MemTotal"]
    except (OSError, KeyError, IndexError, ValueError):
        return 0.0, 0.0


def disk_tier(root):
    path = os.path.abspath(root)
    try:
        while not os.path.exists(path) and path != "/":
            path = os.path.dirname(path)
        dev = os.stat(path).st_dev
        drive = os.path.realpath(f"/sys/dev/block/{os.major(dev)}:{os.minor(dev)}")
        if os.path.isfile(drive + "/partition"):
            drive = os.path.dirname(drive)
        if os.path.basename(drive).startswith("nvme"):
            return "nvme_hot"
        if _text(drive + "/queue/rotational").strip() == "1" and int(_text(drive + "/size")) * 512 >= 10**12:
            return "cold_tb"
    except (ValueError, OSError):
        pass
    return "unknown"


def _which(names, paths):
    for name in names:
        for directory in paths:
            path = os.path.join(directory, name)
            if os.access(path, os.X_OK) and os.path.isfile(path):
                return path
    return None


def _installed_tools(tools, paths):
    # WSL's PATH can contain many mounted Windows directories. Overlap their metadata reads.
    from threading import Thread

    groups = [list(tools.items())[i::4] for i in range(min(4, len(tools)))]
    answers = [[] for _ in groups]
    def search(index):
        answers[index].extend(name for name, aliases in groups[index] if _which(aliases, paths))
    workers = [Thread(target=search, args=(i,)) for i in range(1, len(groups))]
    for worker in workers:
        worker.start()
    try:
        if groups:
            search(0)
    finally:
        for worker in workers:
            worker.join()
    return sorted(name for group in answers for name in group)


def inventory(tools, gpu_timeout=0.30):
    paths = tuple(dict.fromkeys(os.get_exec_path()))
    smi = _which(("nvidia-smi",), paths)
    pid = read_fd = None
    deadline = time.monotonic() + gpu_timeout
    if smi:
        read_fd, write_fd = os.pipe()
        try:
            # Exec the fixed driver query directly. The remaining inventory runs while the driver wakes.
            actions = [(os.POSIX_SPAWN_DUP2, write_fd, 1), (os.POSIX_SPAWN_CLOSE, read_fd),
                       (os.POSIX_SPAWN_CLOSE, write_fd), (os.POSIX_SPAWN_OPEN, 2, os.devnull, os.O_WRONLY, 0)]
            args = [smi, "--query-gpu=compute_cap,memory.total,temperature.gpu", "--format=csv,noheader,nounits"]
            pid = os.posix_spawn(smi, args, os.environ, file_actions=actions)
        except OSError:
            pass
        finally:
            os.close(write_fd)
    try:
        found = _installed_tools(tools, paths)
        if pid is not None:
            while True:
                done, status = os.waitpid(pid, os.WNOHANG)
                if done:
                    pid = None
                    if status == 0:
                        rows = [r.split(",") for r in os.read(read_fd, 8192).decode("ascii").splitlines()]
                        try:
                            cc, mib, temp = max(rows, key=lambda r: (float(r[0]), float(r[1])))
                            return found, ("cuda_modern" if float(cc) >= 7 else "cuda_old"), round(
                                float(mib) / 1024, 3), float(temp) if temp.strip().isdecimal() else None
                        except (IndexError, ValueError):
                            pass
                    break
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.005)
        cards = _names("/sys/class/drm")
        tier = "unknown" if smi or not os.path.isdir("/sys/class/drm") else (
            "display" if any(n.startswith("card") and os.path.exists("/sys/class/drm/" + n + "/device")
                             for n in cards) else "none")
        return found, tier, None, None
    finally:
        if pid is not None:
            try:
                os.kill(pid, 9)
            except ProcessLookupError:
                pass
            os.waitpid(pid, 0)
        if read_fd is not None:
            os.close(read_fd)


def times():
    try:
        with open("/proc/stat", encoding="ascii") as stream:
            row = [int(n) for n in stream.readline().split()[1:9]]
        if len(row) >= 5:
            return row[3] + row[4], sum(row)
    except (OSError, ValueError):
        pass
    return None


def sample(previous, power):
    now = times()
    cpu = None
    if previous and now and now[1] > previous[1]:
        cpu = round(max(0, min(100, 100 * (1 - (now[0] - previous[0]) / (now[1] - previous[1])))), 1)
    free, total = memory_gib()
    try:
        uptime = int(float(_text("/proc/uptime").split()[0]))
    except (OSError, ValueError, IndexError):
        uptime = 0
    for battery in _names("/sys/class/power_supply"):
        try:
            status = _text("/sys/class/power_supply/" + battery + "/status").strip()
            if status == "Discharging":
                power = "battery"
                break
            if status in ("Charging", "Full") and power == "unknown":
                power = "daytime"
        except OSError:
            continue
    return {"power": power, "uptime_s": uptime, "idle_s": None, "cpu_pct": cpu,
            "free_ram_gb": free, "ram_pct": round(100 * (1 - free / total), 1) if total else None}, now


def linux_tensor(root, labels):
    from importlib.util import find_spec

    previous = times()
    tools = {**TOOLS, **{k: (k,) for k in labels.get("extra_tools", [])}}
    found, gpu, vram, temp = inventory(tools)
    static = {"os": "linux", "arch": os.uname().machine.lower(), "cpu_threads": os.cpu_count() or 1,
              "cpu_score": cpu_score(), "gpu_tier": gpu, "vram_gb": vram, "tools": found,
              "net": labels.get("net", "unknown"), "disk_tier": labels.get("disk_tier") or disk_tier(root),
              "sandbox": find_spec("wasmtime") is not None}
    dynamic, counters = sample(previous, labels.get("power", "unknown"))
    return static, {**static, **dynamic, "temp_c": temp}, counters, time.monotonic()


def main(argv=None):
    import argparse
    import json

    parser = argparse.ArgumentParser(prog="chimera-genesis", description=__doc__)
    parser.add_argument("--home", default=os.path.expanduser("~/.chimera-genesis"))
    parser.add_argument("--node")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9782)
    parser.add_argument("--mode", choices=("island", "federated", "spore_only"))
    parser.add_argument("--ready-events", action="store_true",
                        help="emit the measured tensor and bound address before the identity is available")
    args = parser.parse_args(argv)
    boot = None
    if sys.platform.startswith("linux"):
        boot = linux_tensor(os.path.join(args.home, "genesis"), {})
        if args.ready_events:
            print(json.dumps({"event": "capability", "tensor": boot[1]}), flush=True)
    from chimera_tp.platform.genesis.kernel import serve
    return serve(args, boot)


if __name__ == "__main__":
    raise SystemExit(main())
