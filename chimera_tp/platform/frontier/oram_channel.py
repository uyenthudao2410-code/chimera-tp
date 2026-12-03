"""Fixed bucket transport for an existing private duplex stream.

The peer receives only tree identifiers, physical paths and opaque buckets.
The caller owns the stream (local pipes or an authenticated transport) and
chooses the server-side database when starting the peer.
"""

import argparse
import secrets
import struct
import sys
import threading
from pathlib import Path


MAX_TREE = 64 << 20
MAX_BUCKET = 8 * (4096 + 4) + 44
MAX_PATH = 17
U32 = struct.Struct("!I")


def _exact(stream, size):
    data = bytearray()
    while len(data) < size:
        part = stream.read(size - len(data))
        if not part:
            raise EOFError("bucket peer closed the stream")
        data.extend(part)
    return bytes(data)


def _put(stream, value):
    if len(value) > MAX_BUCKET:
        raise ValueError("bucket exceeds protocol limit")
    stream.write(U32.pack(len(value)))
    stream.write(value)


def _get(stream):
    size = U32.unpack(_exact(stream, U32.size))[0]
    if size > MAX_BUCKET:
        raise ValueError("bucket exceeds protocol limit")
    return _exact(stream, size)


def _path(ids):
    if not 1 <= len(ids) <= MAX_PATH or ids[0] != 1 or any(b // 2 != a for a, b in zip(ids, ids[1:])):
        raise ValueError("expected one root-to-leaf physical path")
    return bytes([len(ids)]) + struct.pack(f"!{len(ids)}I", *ids)


class BucketChannel:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self._lock = threading.Lock()

    def _reply(self):
        self.writer.flush()
        status = _exact(self.reader, 1)
        if status == b"E":
            raise ValueError(_get(self.reader).decode("ascii", errors="replace"))
        if status != b"K":
            raise ValueError("unexpected bucket peer response")

    def initialize(self, buckets):
        self.initialize_once(secrets.token_hex(16), buckets)

    def initialize_once(self, tree_id, buckets):
        identity = bytes.fromhex(tree_id)
        if len(identity) != 16:
            raise ValueError("expected 128-bit tree identity")
        with self._lock:
            self.writer.write(b"I" + identity)
            for bucket in buckets:
                _put(self.writer, bucket)
            _put(self.writer, b"")
            self._reply()

    def read(self, ids):
        with self._lock:
            self.writer.write(b"R" + _path(ids))
            self._reply()
            return [_get(self.reader) for _ in ids]

    def write(self, ids, values):
        if len(values) != len(ids):
            raise ValueError("bucket count mismatch")
        with self._lock:
            self.writer.write(b"W" + _path(ids))
            for value in values:
                _put(self.writer, value)
            self._reply()


def _initial_buckets(reader):
    total = 0
    count = 0
    while True:
        bucket = _get(reader)
        if not bucket:
            return
        total += len(bucket)
        count += 1
        if total > MAX_TREE or count > 131071:
            raise ValueError("tree exceeds bounded allocation")
        yield bucket


def serve(reader, writer, database):
    """One stream serves a single database. The wire cannot name files or execute commands."""
    from .path_oram import SqliteTree

    tree = SqliteTree(database)
    while operation := reader.read(1):
        try:
            if operation == b"I":
                identity = _exact(reader, 16).hex()
                buckets = _initial_buckets(reader)
                try:
                    tree.initialize_once(identity, buckets)
                finally:
                    # An idempotent retry may have found the fully committed tree.
                    for _ in buckets:
                        pass
                response = []
            elif operation in (b"R", b"W"):
                count = _exact(reader, 1)[0]
                if not 1 <= count <= MAX_PATH:
                    raise ValueError("invalid physical path length")
                ids = struct.unpack(f"!{count}I", _exact(reader, U32.size * count))
                _path(ids)
                if operation == b"R":
                    response = tree.read(ids)
                else:
                    tree.write(ids, [_get(reader) for _ in ids])
                    response = []
            else:
                raise ValueError("unknown bucket operation")
            writer.write(b"K")
            for bucket in response:
                _put(writer, bucket)
            writer.flush()
        except (EOFError, BrokenPipeError):
            return
        except (OSError, ValueError, struct.error) as error:
            writer.write(b"E")
            _put(writer, type(error).__name__.encode("ascii"))
            writer.flush()
            return


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    serve(sys.stdin.buffer, sys.stdout.buffer, parser.parse_args().database)
