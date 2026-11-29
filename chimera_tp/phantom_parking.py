"""Cooperative ownership of a Linux PHANTOM server's negotiated sockets.

Used only by a supervisor preparing an idle handoff. A reader reaches a
boundary after completing a TCP read or an entire encrypted datagram.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
import errno
import ipaddress
import json
import os
import socket
import stat
import struct
import sys
import threading
import time


class TransportBusy(RuntimeError):
    """The current process still owns work that requires a Python reader."""


class TransportReaders:
    def __init__(self):
        self._changed = threading.Condition()
        self._active = 0
        self._owner = None
        self.requested = False
        self.retired = False
        self._closing = False

    def _done(self):
        with self._changed:
            self._active -= 1
            self._changed.notify_all()

    def run(self, target, *args):
        """Newly created threads also wait before touching a shared socket."""
        with self._changed:
            self._changed.wait_for(lambda: not self.requested or self.retired or self._closing)
            if self.retired or self._closing:
                return
            self._active += 1
        try:
            target(*args)
        finally:
            self._done()

    def offer(self, target, offer):
        # An admitted negotiation can still spawn a reader. run() makes that
        # reader wait if a freeze started before its first instruction.
        with self._changed:
            if self.requested or self.retired or self._closing:
                raise TransportBusy("transport ownership is changing")
            self._active += 1
        try:
            return target(offer)
        finally:
            self._done()

    def at_boundary(self):
        with self._changed:
            if self.requested:
                self._active -= 1
                self._changed.notify_all()
                try:
                    self._changed.wait_for(lambda: not self.requested or self.retired)
                finally:
                    self._active += 1
            return self.retired or self._closing

    def close(self):
        with self._changed:
            if self._owner == threading.get_ident() and not self.retired:
                raise TransportBusy("release handoff ownership before closing the server")
            self._closing = True
            self._changed.notify_all()
            self._changed.wait_for(lambda: self._owner is None or self.retired)

    @contextmanager
    def freeze(self, timeout=2.0):
        with self._changed:
            if self.requested or self.retired or self._closing:
                raise TransportBusy("transport is unavailable for handoff")
            self._owner = threading.get_ident()
            self.requested = True
        try:
            with self._changed:
                ready = self._changed.wait_for(lambda: self._active == 0 or self._closing, timeout)
                if not ready or self._closing:
                    raise TransportBusy("transport readers did not reach a boundary")
            yield
        finally:
            with self._changed:
                self._owner = None
                self.requested = False
                self._changed.notify_all()

    def require_frozen(self):
        with self._changed:
            if (self._owner != threading.get_ident() or self._active or self.retired
                    or self._closing or not self.requested):
                raise TransportBusy("handoff requires exclusive ownership")

    def retire(self):
        """Commit after the successor or supervisor has taken the descriptors."""
        with self._changed:
            self.require_frozen()
            self.retired = True
            self._changed.notify_all()


MAX_STREAMS = 64  # Limit accepted by chimera_spine --watch-streams.
MAX_RECORD = 4 * 1024 * 1024
IDLE_RECORD = struct.Struct("!4sIQQQ32s")
HANDOFF_REPORT = struct.Struct("!4sIQQQQQ")


def _identity(sock):
    if not sys.platform.startswith("linux"):
        raise TransportBusy("native parking requires Linux socket inodes")
    info = os.fstat(sock.fileno())
    return [info.st_dev, info.st_ino]


def _check_stream_socket(server, sock, cid, target):
    from .phantom_tunnel import _REV_CONN_MASK

    local, peer = sock.getsockname(), sock.getpeername()
    if (sock.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM
            or not ipaddress.ip_address(local[0]).is_loopback or not ipaddress.ip_address(peer[0]).is_loopback):
        raise TransportBusy("only connected loopback application sockets can be parked")
    if cid & _REV_CONN_MASK:
        allowed = target in server.reverse_forwards.values()
    else:
        allowed = target in server.allowed_forward_ports and peer[:2] == server._local_destination(target)
    if not allowed:
        raise TransportBusy("stream destination is outside the current forwarding policy")


def _stream_state(server, stream):
    # Protocol deadlines keep the incumbent awake. Bytes still in either
    # kernel receive queue belong to the inherited socket and survive a park.
    if (stream.closed or not stream.open_acked or stream.tx_buffer or stream.rx_chunks
            or stream.rx_fin_seq is not None or stream.tx_fin_seq is not None
            or stream.tx_eof_local or stream.rx_eof_sent):
        raise TransportBusy("stream has pending acknowledgements, gaps or shutdown")
    _check_stream_socket(server, stream.tcp_sock, stream.conn_id, stream.open_target_port)
    return {
        "socket": _identity(stream.tcp_sock),
        "conn_id": stream.conn_id, "open_target_port": stream.open_target_port,
        "next_tx_seq": stream.next_tx_seq, "rx_next_seq": stream.rx_next_seq,
        "prefer_v9": stream.prefer_v9, "created_at": stream.created_at,
        "last_activity": stream.last_activity, "tx_pkts_sent": stream.tx_pkts_sent,
        "nacks_seen": stream.nacks_seen, "fec_tx_start": stream.fec_tx_start,
        "fec_tx_group": [block.hex() for block in stream.fec_tx_group],
        "fec_rx_cache": [[seq, block.hex()] for seq, block in stream.fec_rx_cache.items()],
    }


def _tcp_endpoint(addr):
    ip = ipaddress.ip_address(addr[0])
    return (getattr(ip, "ipv4_mapped", None) or ip, addr[1])


def _check_resident_endpoints(streams):
    """A loopback client or backend inside the retiring process cannot survive its exit."""
    peers = {(_tcp_endpoint(s.tcp_sock.getpeername()), _tcp_endpoint(s.tcp_sock.getsockname()))
             for s in streams}
    if not peers:
        return
    try:
        with os.scandir("/proc/self/fd") as entries:
            for file in entries:
                try:
                    fd = int(file.name)
                    if not stat.S_ISSOCK(os.fstat(fd).st_mode):
                        continue
                    with socket.socket(fileno=os.dup(fd)) as candidate:
                        if candidate.family not in (socket.AF_INET, socket.AF_INET6):
                            continue
                        if candidate.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM:
                            continue
                        try:
                            remote = candidate.getpeername()
                        except OSError:
                            continue
                        pair = _tcp_endpoint(candidate.getsockname()), _tcp_endpoint(remote)
                        if pair in peers:
                            raise TransportBusy("the retiring Python process owns the application endpoint")
                except (FileNotFoundError, ValueError):
                    continue
                except OSError as exc:
                    if exc.errno != errno.EBADF:
                        raise
    except OSError as exc:
        raise TransportBusy("cannot identify local socket owners") from exc


@dataclass(repr=False)
class ParkedSession:
    """Private pipe records and duplicate sockets owned by the capture context."""

    sockets: tuple[socket.socket, ...]
    reader_record: bytes
    idle_record: bytes


@contextmanager
def capture_session(server, *, native_nonces=256):
    """Capture one drained direct session while all server readers are frozen."""
    server._parking.require_frozen()
    if len(server._sessions) != 1:
        raise TransportBusy("parking requires one negotiated session")
    sess, = server._sessions.values()
    if (not sess.punched or sess.sock is None or sess.peer_udp is None or len(sess.key) != 32
            or len(sess.conns) > MAX_STREAMS):
        raise TransportBusy("session is ineligible for native idle")
    if type(native_nonces) is not int or not 0 <= native_nonces < (1 << 63) - 1 - server._tx_counter:
        raise ValueError("invalid native nonce reservation")
    first = server._tx_counter + 1
    end = server._tx_counter + native_nonces
    streams = list(sess.conns.values())
    stream_states = [_stream_state(server, stream) for stream in streams]
    _check_resident_endpoints(streams)
    state = {
        "version": 2, "udp": _identity(sess.sock), "peer": list(sess.peer_udp),
        "sid": sess.session_id, "key": sess.key.hex(), "token": sess.token_bytes.hex(),
        "fast": sess.prefer_v9, "last_rx": sess.last_rx, "rx_counter": sess.last_peer_counter,
        "tx_counter": end, "native_report": bool(native_nonces), "next_reverse": server._next_rev_cid,
        "stats": [server._bytes_tx, server._bytes_rx, server._fec_sent, server._fec_recovered],
        "streams": stream_states,
    }
    raw = json.dumps(state, separators=(",", ":"), allow_nan=False).encode("ascii")
    if len(raw) > MAX_RECORD:
        raise TransportBusy("session record exceeds the handoff budget")
    with ExitStack() as owned:
        copies = tuple(owned.enter_context(sock.dup()) for sock in (sess.sock, *(s.tcp_sock for s in streams)))
        # Burn this range even on rollback. The incumbent and a later reader
        # must never encrypt two different packets with the same key/nonce.
        server._tx_counter = end
        native = IDLE_RECORD.pack(b"PHI2", sess.session_id, first, end, sess.last_peer_counter,
                                  sess.key) if native_nonces else b""
        yield ParkedSession(copies, struct.pack("!I", len(raw)) + raw, native)


def _apply_handoff_report(state, report):
    if len(report) != HANDOFF_REPORT.size:
        raise ValueError("missing native handoff report")
    magic, sid, reservation, counter, last_rx_ns, received, sent = HANDOFF_REPORT.unpack(report)
    if ((magic, sid, reservation) != (b"PHR1", state["sid"], state["tx_counter"])
            or not state["rx_counter"] <= counter < 1 << 63 or sent > received
            or bool(last_rx_ns) != (counter > state["rx_counter"])):
        raise ValueError("native handoff report does not match the reserved session")
    if last_rx_ns:
        latest = last_rx_ns / 1_000_000_000
        if not state["last_rx"] <= latest <= time.monotonic():
            raise ValueError("native handoff supplied an invalid receive timestamp")
        state["last_rx"] = latest
    state["rx_counter"] = counter
    state["stats"][0] += sent
    state["stats"][1] += received


def restore_session(server, reader, sockets, *, frozen=False):
    """Install inherited descriptors on a fresh server before starting any reader."""
    from .phantom_tunnel import _ServerSession, _TunnelStream

    if server._sessions or server._threads or server._parking is None or server._stop.is_set():
        raise ValueError("restore requires a fresh managed server")
    if frozen:
        server._parking.require_frozen()
    size, = struct.unpack("!I", reader.read(4))
    if not 0 < size <= MAX_RECORD:
        raise ValueError("invalid session record size")
    raw = reader.read(size)
    if len(raw) != size:
        raise ValueError("incomplete session record")
    state = json.loads(raw)
    rows = state["streams"]
    ids = [_identity(sock) for sock in sockets]
    if (state["version"] != 2 or len(rows) > MAX_STREAMS
            or ids != [state["udp"], *(row["socket"] for row in rows)]
            or len(set(map(tuple, ids))) != len(ids)):
        raise ValueError("inherited sockets do not match the session")
    if state["native_report"]:
        _apply_handoff_report(state, reader.read(HANDOFF_REPORT.size))
    peer = tuple(state["peer"])
    if (sockets[0].getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_DGRAM
            or sockets[0].getpeername() != peer):
        raise ValueError("direct UDP peer changed")
    with ExitStack() as staging:
        udp = staging.enter_context(sockets[0].dup())
        udp.setblocking(False)
        sess = _ServerSession(state["sid"], bytes.fromhex(state["key"]), bytes.fromhex(state["token"]),
                              punched=True, sock=udp, peer_udp=peer, last_rx=state["last_rx"],
                              prefer_v9=state["fast"], last_peer_counter=state["rx_counter"])
        for row, inherited in zip(rows, sockets[1:]):
            cid = row["conn_id"]
            _check_stream_socket(server, inherited, cid, row["open_target_port"])
            if cid in sess.conns:
                raise ValueError("duplicate stream identifier")
            values = dict(row)
            del values["socket"]
            values["fec_tx_group"] = [bytes.fromhex(block) for block in row["fec_tx_group"]]
            values["fec_rx_cache"] = {seq: bytes.fromhex(block) for seq, block in row["fec_rx_cache"]}
            tcp = staging.enter_context(inherited.dup())
            sess.conns[cid] = _TunnelStream(tcp_sock=tcp, open_acked=True, **values)
        with (nullcontext() if frozen else server._parking.freeze()):
            server._sessions[sess.session_id] = sess
            server._tx_counter = state["tx_counter"]
            server._next_rev_cid = state["next_reverse"]
            server._bytes_tx, server._bytes_rx, server._fec_sent, server._fec_recovered = state["stats"]
            try:
                for stream in sess.conns.values():
                    server._start_pump(sess, stream)
                worker = server._start_reader(server._run_direct_session, sess, peer[0], [], 0)
                server._threads.append(worker)
            except BaseException:
                if not frozen:
                    server._parking.retire()
                server._sessions.clear()
                raise
            staging.pop_all()  # Descriptor ownership passed to the server.
    return sess
