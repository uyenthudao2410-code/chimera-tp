"""Check tail-loss recovery from the Windows TCP stack to a local WSL2 guest.

Use a private WSL NAT interface, one ephemeral listener and synthetic payloads.
Each trial attaches a constant drop filter only to its own connected receive
socket, never to a device, namespace or real connection. Windows SIO_TCP_INFO
must confirm any lost command. All attempts, including invalid timings, stay
in the result. This is a lab measurement, separate from a real RDP session.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import platform
import secrets
import select
import socket
import struct
import subprocess
import time

from benchmarks.display_analysis import dist
from benchmarks.run_display_matrix import write_json

# Windows SDK 10.0.26100.0, shared/mstcpip.h TCP_INFO_v0 and shared/ws2def.h.
TCP_INFO_V0 = struct.Struct("<IIQB3x7IQQ5IB3x")
SIO_TCP_INFO = 0x18000000 | 0xC0000000 | 39


def counters(stream):
    winsock = ctypes.WinDLL("ws2_32")
    ioctl = winsock.WSAIoctl
    ptr = ctypes.c_void_p
    word = ctypes.c_uint32
    ioctl.argtypes = [ctypes.c_size_t, word, ptr, word, ptr, word, ptr, ptr, ptr]
    ioctl.restype = ctypes.c_int
    version, received = word(0), word(0)
    raw = ctypes.create_string_buffer(TCP_INFO_V0.size)
    if ioctl(stream.fileno(), SIO_TCP_INFO, ctypes.byref(version), 4, raw, len(raw),
             ctypes.byref(received), None, None) != 0:
        raise OSError(winsock.WSAGetLastError(), "SIO_TCP_INFO")
    if received.value != len(raw):
        raise ValueError("unexpected TCP_INFO structure")
    data = TCP_INFO_V0.unpack(raw)
    delta = dict(zip(("retransmitted_bytes", "fast_retrans", "duplicate_acks", "timeouts"), data[14:18]))
    return data[1], delta


def schedule(rounds):
    for i in range(rounds):
        for lose in ((False, True) if i % 2 else (True, False)):
            for limit in (range(4) if (i + lose) % 2 else reversed(range(4))):
                yield i + 1, lose, limit


def probe_sizes(size, staged):
    if type(staged) is not bool or (staged and size != 15):
        raise ValueError("a staged trial starts with one short probe")
    return (15, 1536) if staged else (size,) * 3


def verify(record):
    loss, probes = record["loss"], record["probes"]
    tx = record["delta"]
    size = record.get("probe_size", 15)
    mss = record.get("mss")
    if "mss" in record and (type(mss) is not int or not 536 <= mss <= 65535):
        raise ValueError("unexpected TCP segment size")
    if type(size) is not int or size not in (15, 1536):
        raise ValueError("unrecognized probe size")
    plan = probe_sizes(size, record.get("staged", False))
    if (type(probes) is not int or type(record["limit"]) is not int
            or not 0 <= probes <= record["limit"] <= len(plan)):
        raise ValueError("invalid probe count")
    # The sender can retransmit a contiguous range including later probes.
    # Account for every byte. An application-level duplicate is still fatal.
    # Coalescing can span short writes, but one retransmitted segment
    # cannot exceed the observed MSS. Do not guess the MSS from the loss.
    sizes = {55 + sum(plan[:n]) for n in range(probes + 1)} if loss else {0}
    if mss:
        sizes = {min(mss, n) for n in sizes}
    if (type(loss) is not bool or not isinstance(tx, dict)
            or set(tx) != {"retransmitted_bytes", "fast_retrans", "duplicate_acks", "timeouts"}
            or any(type(v) is not int or v < 0 for v in tx.values())
            or tx["retransmitted_bytes"] not in sizes
            or (not loss and (tx["fast_retrans"] or tx["timeouts"]))
            or type(record["ms"]) not in (float, int) or not 0 < record["ms"] < 1600):
        raise ValueError("missing retransmission evidence or unexpected loss")
    if (type(record["sent"]) is not int or type(record["received"]) is not int
            or (record["sent"], record["received"]) != (55 + sum(plan[:probes]), 580 + 11 * probes)):
        raise ValueError("invalid synthetic byte counters")
    stamps = record.get("probe_ms")
    if "staged" in record or "probe_ms" in record:
        if (not isinstance(stamps, list) or len(stamps) != probes
                or any(type(t) not in (int, float) or not 0 < t <= record["ms"] for t in stamps)
                or any(y <= x for x, y in zip(stamps, stamps[1:]))
                or (record.get("staged") and probes == 2 and stamps[1] - stamps[0] < 15.9)):
            raise ValueError("invalid probe clock")


# Run a single child. The guest trusts only the local Windows side of
# the WSL virtual adapter and the ephemeral token delivered on stdin.
RECEIVER = r"""
import ctypes
from ipaddress import IPv4Interface
import json, platform, secrets, socket, subprocess, sys, time

if 'microsoft-standard-WSL2' not in platform.release():
    raise RuntimeError('private WSL2 NAT required')
def ip(*args):
    return json.loads(subprocess.check_output(['ip', '-j', '-4', *args]))
nic = ip('addr', 'show', 'dev', 'eth0')[0]['addr_info'][0]
addr = IPv4Interface(nic['local'] + '/' + str(nic['prefixlen']))
gateway = ip('route', 'show', 'default', 'dev', 'eth0')[0]['gateway']
if not addr.is_private or addr.is_loopback or addr.network.prefixlen < 16:
    raise RuntimeError('private WSL2 address required')
config = json.loads(sys.stdin.readline())
sizes = config['sizes']
if sizes not in ([15]*3, [1536]*3, [15, 1536]):
    raise ValueError('invalid probe')
token = bytes.fromhex(config['token'])
if len(token) != 32 or config['gate'] != gateway or not 1 <= config['count'] <= 320:
    raise ValueError('invalid test configuration')
class Program(ctypes.Structure):
    _fields_ = [('size', ctypes.c_ushort), ('instructions', ctypes.c_void_p)]
reject = ctypes.create_string_buffer(bytes((6,0,0,0,0,0,0,0)))
program = Program(1, ctypes.addressof(reject))
def read(sock, data):
    if not secrets.compare_digest(sock.recv(len(data), socket.MSG_WAITALL), data):
        raise RuntimeError('unexpected test data')
with socket.socket() as listener:
    listener.settimeout(12)
    listener.bind((str(addr.ip), 0))
    listener.listen(1)
    print(json.dumps([str(addr.ip), listener.getsockname()[1], platform.release()]), flush=True)
    for i in range(config['count']):
        stream, peer = listener.accept()
        with stream:
            if peer[0] != gateway:
                raise RuntimeError('unexpected virtual adapter')
            stream.settimeout(3)
            stream.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            read(stream, token)
            stream.sendall(b'Z'*580)
            stream.setsockopt(socket.IPPROTO_TCP, socket.TCP_QUICKACK, 1)
            lose = sys.stdin.readline().strip()
            if lose == '1':
                # Linux asm-generic/socket.h SO_ATTACH_FILTER and SO_DETACH_FILTER.
                stream.setsockopt(socket.SOL_SOCKET, 26, bytes(program))
            elif lose != '0':
                raise RuntimeError('invalid trial')
            print('ready', flush=True)
            if sys.stdin.readline().strip() != 'sent':
                raise RuntimeError('incomplete trial')
            if lose == '1':
                time.sleep(.002)
                stream.setsockopt(socket.SOL_SOCKET, 27, 0)
            read(stream, b'K'*55)
            time.sleep(.009)
            stream.sendall(b'F'*580)
            n = 0
            while True:
                kind = stream.recv(1)
                if not kind:
                    break
                if kind != b'P' or n >= len(sizes):
                    raise RuntimeError('unexpected command')
                read(stream, b'P'*(sizes[n] - 1))
                stream.sendall(b'Q'*11)
                n += 1
            print(n, flush=True)
"""


def read(stream, length):
    data = bytearray()
    while len(data) < length:
        part = stream.recv(length - len(data))
        if not part:
            raise OSError("truncated reply")
        data.extend(part)
    return bytes(data)


def write(proc, value):
    print(value, file=proc.stdin, flush=True)


def measure(proc, target, token, loss, limit, delay, size, nagle, staged):
    sizes = probe_sizes(size, staged)
    with socket.create_connection(target, timeout=3) as stream:
        stream.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, int(not nagle))
        if stream.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY) != int(not nagle):
            raise RuntimeError("unexpected TCP policy")
        stream.sendall(token)
        if read(stream, 580) != b"Z" * 580:
            raise ValueError("invalid warmup response")
        time.sleep(.025)
        mss, before = counters(stream)
        write(proc, int(loss))
        if proc.stdout.readline().strip() != "ready":
            raise RuntimeError("missing test signal")
        start = time.perf_counter()
        stream.sendall(b"K" * 55)
        write(proc, "sent")
        probes = 0
        stamps = []
        deadline = start + delay / 1000
        while probes < limit:
            remaining = deadline - time.perf_counter()
            if select.select([stream], [], [], max(0, remaining))[0]:
                break
            stamp = time.perf_counter()
            stamps.append(round((stamp - start) * 1000, 3))
            stream.sendall(b"P" * sizes[probes])
            probes += 1
            deadline = stamp + .016 if staged else start + (delay + probes * 7) / 1000
        frame = read(stream, 580)
        elapsed = round((time.perf_counter() - start) * 1000, 3)
        if frame != b"F" * 580 or read(stream, 11 * probes) != b"Q" * (11 * probes):
            raise RuntimeError("reply order or contents changed")
        final_mss, after = counters(stream)
        if final_mss != mss:
            raise RuntimeError("TCP segment size changed during the trial")
        stream.shutdown(socket.SHUT_WR)
        if stream.recv(1):
            raise ValueError("duplicate frame or probe")
    if proc.stdout.readline().strip() != str(probes):
        raise ValueError("probe count changed in transit")
    return dict(loss=loss, limit=limit, probes=probes, ms=elapsed, probe_size=size, mss=mss,
                staged=staged, probe_ms=stamps,
                sent=55 + sum(sizes[:probes]), received=580 + 11 * probes,
                delta={k: v - before[k] for k, v in after.items()})


def run(args):
    import psutil

    if os.name != "nt" or args.out.exists():
        raise ValueError("Windows and a new result path required")
    nics = [entry for k, values in psutil.net_if_addrs().items()
            if k.startswith("vEthernet (WSL") for entry in values if entry.family == socket.AF_INET]
    if len(nics) != 1:
        raise ValueError("one private WSL adapter required")
    local = nics[0]
    network = IPv4Network((local.address, local.netmask), strict=False)
    if not network.is_private or network.prefixlen < 16:
        raise ValueError("private WSL virtual adapter required")
    sizes = probe_sizes(args.size, args.staged)
    plan = [row for row in schedule(args.rounds) if row[2] <= len(sizes)]
    nonce = secrets.token_bytes(32)
    rows = []
    with subprocess.Popen(
        ["wsl.exe", "-d", "Ubuntu", "--exec", "python3", "-I", "-u", "-c", RECEIVER],
        text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW,
    ) as proc:
        try:
            write(proc, json.dumps(dict(gate=local.address, token=nonce.hex(), count=len(plan), sizes=sizes)))
            host, port, guest = json.loads(proc.stdout.readline())
            if IPv4Address(host) not in network or host == local.address or not 1024 <= port <= 65535:
                raise RuntimeError("outside private WSL adapter")
            for turn, loss, limit in plan:
                row = measure(proc, (host, port), nonce, loss, limit, args.delay, args.size, args.nagle, args.staged)
                row["turn"] = turn
                try:
                    verify(row)
                except ValueError as exc:
                    row["invalid"] = str(exc)
                rows.append(row)
            proc.wait(timeout=5)
            if proc.returncode:
                raise RuntimeError("guest exit " + str(proc.returncode))
        finally:
            if proc.poll() is None:
                proc.stdin.close()
    groups = {}
    for loss in (False, True):
        for limit in range(len(sizes) + 1):
            group = [r for r in rows if r["loss"] == loss and r["limit"] == limit and not r.get("invalid")]
            label = ("lost" if loss else "clean") + str(limit)
            groups[label] = {
                "ms": dist([r["ms"] for r in group]) if group else None,
                "fast": sum(r["delta"]["fast_retrans"] > 0 for r in group),
                "timeouts": sum(r["delta"]["timeouts"] > 0 for r in group),
                "probes": sum(r["probes"] for r in group),
            }
            print(label, groups[label])
    invalid = sum(bool(r.get("invalid")) for r in rows)
    write_json(args.out, dict(
        schema="chimera.tcp.windows-wsl.v1", windows=platform.version(), wsl=guest,
        script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        first_probe_ms=args.delay, probe_interval_ms=16 if args.staged else 7,
        staged=args.staged, rounds=args.rounds, invalid=invalid,
        tcp_nodelay=not args.nagle, probe_size=args.size,
        groups=groups, attempts=rows,
        scope="Windows to WSL2 NAT. 55-byte command, 9 ms synthetic paint, 580-byte response. "
              "Local test socket only. No real input, browser, SSH, RDP, or screen capture.",
    ))
    if invalid:
        raise RuntimeError(str(invalid) + " unverified trials")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--rounds", type=int, choices=range(1, 41), default=12)
    parser.add_argument("--delay", type=int, choices=range(15, 96), default=20)
    parser.add_argument("--nagle", action="store_true", help="simulate a buffering transport hop")
    parser.add_argument("--size", type=int, choices=(15, 1536), default=15)
    parser.add_argument("--staged", action="store_true", help="escalate once after 16 ms without a reply")
    run(parser.parse_args())
