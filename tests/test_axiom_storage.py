"""Fault injection and independent byte-level checks for the experimental storage primitives."""

import math
import os
import sqlite3
import tempfile
import json
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch
from zlib import crc32

from chimera_tp.platform.frontier.lrc_diamond import Diamond
from chimera_tp.platform.frontier.oram_store import DurableORAM
from chimera_tp.platform.frontier.path_oram import MemoryTree, PathORAM, SqliteTree


class PathStorageTests(unittest.TestCase):
    def test_access_schedule_reencrypts_every_bucket(self):
        tree = MemoryTree()
        store = PathORAM(13, 8, backend=tree)
        expected = [bytes(8)] * 13
        for j in range(128):
            i = j * 5 % 13 if j % 2 else 0
            item = j.to_bytes(8, "big") if j % 3 else None
            before = dict(tree.buckets)
            value, info = store.access(i, item)
            self.assertEqual(value, expected[i])
            if item is not None:
                expected[i] = item
            changed = {k for k in before if tree.buckets[k] != before[k]}
            self.assertEqual(changed, set(info["path"]))
            self.assertEqual(len(changed), 1 + math.ceil(math.log2(13)))
            self.assertEqual(info["transferred_bytes"], sum(2*len(tree.buckets[k]) for k in changed))
        restored = PathORAM.resume(tree, store.checkpoint())
        self.assertEqual([restored.access(i)[0] for i in range(13)], expected)

    def test_tampering_and_bucket_replay_do_not_advance_state(self):
        tree = MemoryTree()
        client = PathORAM(8, 8, backend=tree)
        previous = tree.buckets[1]
        client.access(3, b"original")
        current = tree.buckets[1]
        checkpoint = client.checkpoint()
        for invalid in (previous, current[:-1] + bytes([current[-1] ^ 1]), current[:-1]):
            with self.subTest(length=len(invalid)):
                tree.buckets[1] = invalid
                with self.assertRaises(ValueError):
                    client.access(3)
                self.assertEqual(checkpoint, client.checkpoint())
        tree.buckets[1] = current
        self.assertEqual(client.access(3)[0], b"original")

    def test_init_recovers_on_both_sides_of_server_commit(self):
        for commit in (False, True):
            with self.subTest(commit=commit), tempfile.TemporaryDirectory() as root:
                private, bucket = Path(root)/"client", Path(root)/"tree.db"
                initialize = SqliteTree.initialize_once

                def crash(server, token, values):
                    if commit:
                        initialize(server, token, values)
                    raise OSError("interrupted initialization")

                with patch.object(SqliteTree, "initialize_once", crash), self.assertRaises(OSError):
                    DurableORAM(private, bucket, count=8, block_bytes=8)
                restarted = DurableORAM(private, bucket)
                self.assertEqual(restarted.access(2, b"survives")[0], bytes(8))
                self.assertEqual(DurableORAM(private, bucket).access(2)[0], b"survives")

    def test_durable_update_recovers_before_and_after_server_commit(self):
        for commit in (False, True):
            with self.subTest(commit=commit), tempfile.TemporaryDirectory() as root:
                private, bucket = Path(root)/"client", Path(root)/"tree.db"
                client = DurableORAM(private, bucket, count=8, block_bytes=8)
                client.access(1, b"previous")
                write = SqliteTree.write

                def crash(server, indices, values):
                    if commit:
                        write(server, indices, values)
                    raise OSError("interrupted path commit")

                with patch.object(SqliteTree, "write", crash), self.assertRaises(OSError):
                    client.access(1, b"replayed")
                reopened = DurableORAM(private, bucket)
                self.assertEqual(reopened.access(1)[0], b"replayed")
                with closing(sqlite3.connect(reopened.client)) as db:
                    self.assertIsNone(db.execute("SELECT pending FROM client").fetchone()[0])

    def test_independent_clients_serialize_updates(self):
        with tempfile.TemporaryDirectory() as root:
            private, bucket = Path(root)/"client", Path(root)/"tree.db"
            first = DurableORAM(private, bucket, count=8, block_bytes=8)
            second = DurableORAM(private, bucket)
            with ThreadPoolExecutor(2) as pool:
                pending = [pool.submit(client.access, i, bytes([i+1])*8)
                           for i, client in enumerate([first, second])]
                for task in pending:
                    self.assertEqual(task.result(timeout=15)[0], bytes(8))
            for i in range(2):
                self.assertEqual(first.access(i)[0], bytes([i+1])*8)

    def test_private_client_reopens_external_bucket_peer(self):
        from chimera_tp.platform.frontier import oram_channel

        class Capture:
            def __init__(self, writer):
                self.writer, self.data = writer, bytearray()

            def write(self, data):
                self.data.extend(data)
                return self.writer.write(data)

            def flush(self):
                self.writer.flush()

        with tempfile.TemporaryDirectory() as root:
            private, server = Path(root)/"client", Path(root)/"server.db"

            # An explicit distro runs the same storage checks across the Windows/WSL boundary.
            package_root = Path(oram_channel.__file__).resolve().parents[3]
            peer = [sys.executable]
            paths = [str(package_root), str(server)]
            distro = os.environ.get("CHIMERA_TEST_ORAM_WSL_DISTRO")
            if distro:
                if os.name != "nt":
                    self.fail("CHIMERA_TEST_ORAM_WSL_DISTRO requires a Windows client")
                wsl = ["wsl.exe", "--distribution", distro, "--exec"]
                paths = [
                    subprocess.check_output(
                        [*wsl, "wslpath", "-a", "-u", Path(p).as_posix()],
                        text=True, timeout=20,
                    ).strip()
                    for p in paths
                ]
                peer = [*wsl, "python3"]

            @contextmanager
            def connect():
                code = (
                    "import sys\n"
                    "sys.path.insert(0, sys.argv[1])\n"
                    "from chimera_tp.platform.frontier.oram_channel import serve\n"
                    "serve(sys.stdin.buffer, sys.stdout.buffer, sys.argv[2])"
                )
                proc = subprocess.Popen(
                    [*peer, "-I", "-S", "-c", code, *paths],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                with proc:
                    writer = Capture(proc.stdin)
                    try:
                        yield oram_channel.BucketChannel(proc.stdout, writer), writer
                    finally:
                        proc.stdin.close()
                        try:
                            self.assertEqual(proc.wait(10), 0, proc.stderr.read().decode())
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            raise

            secret = b"private numeric calibration".ljust(64,b"#")
            with connect() as (channel, stream):
                client = DurableORAM(private, backend=channel, count=32, block_bytes=64)
                with closing(sqlite3.connect(client.client)) as db:
                    state = json.loads(db.execute("SELECT state FROM client").fetchone()[0])
                writes = []
                for i in range(10):
                    stream.data.clear()
                    client.access(i, secret)
                    writes.append(len(stream.data))
                    self.assertNotIn(bytes.fromhex(state["key"]), stream.data)
                    self.assertNotIn(secret, stream.data)
                self.assertEqual(len(set(writes)), 1)
            with connect() as (channel, stream):
                client = DurableORAM(private, backend=channel)
                for i in range(10):
                    stream.data.clear()
                    self.assertEqual(client.access(i)[0], secret)
                    self.assertEqual(len(stream.data), writes[0])
            self.assertNotIn(secret, server.read_bytes())

    def test_rejects_underestimated_tree_and_invalid_checkpoint(self):
        with self.assertRaises(ValueError):
            PathORAM(9000, 800)
        client = PathORAM(4, 4)
        state = client.checkpoint()
        for changes in (dict(limit=-1), dict(positions=[]), dict(versions=[-1]*8)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                PathORAM.resume(client.backend, {**state, **changes})

    def test_durable_oram_4096_incremental_wal_latency_dpapi_and_migration(self):
        import statistics
        import time

        with tempfile.TemporaryDirectory() as root:
            private, bucket = Path(root) / "client", Path(root) / "tree.db"
            samples_ms = []
            with DurableORAM(private, bucket, count=4096, block_bytes=64) as store:
                for i in range(30):
                    payload = f"block-{i:04d}".encode().ljust(64, b".")
                    t0 = time.perf_counter_ns()
                    prev, info = store.access(i, payload)
                    samples_ms.append((time.perf_counter_ns() - t0) / 1e6)
                    self.assertEqual(prev, bytes(64))
                    self.assertEqual(len(info["path"]), 13)
                for i in range(30):
                    expected = f"block-{i:04d}".encode().ljust(64, b".")
                    t0 = time.perf_counter_ns()
                    seen, _ = store.access(i)
                    samples_ms.append((time.perf_counter_ns() - t0) / 1e6)
                    self.assertEqual(seen, expected)
            median_ms = statistics.median(samples_ms)
            self.assertLess(median_ms, 8.0, f"DurableORAM N=4096 median latency too high: {median_ms:.3f}ms")

            # Verify normalized WAL SQLite layout and DPAPI key protection on Windows.
            with closing(sqlite3.connect(private / "oram-client.sqlite3")) as db:
                mode = db.execute("PRAGMA journal_mode").fetchone()[0]
                state = json.loads(db.execute("SELECT state FROM client WHERE id=1").fetchone()[0])
                pending = db.execute("SELECT pending FROM client WHERE id=1").fetchone()[0]
                pos_count = db.execute("SELECT count(*) FROM positions").fetchone()[0]
                ver_count = db.execute("SELECT count(*) FROM versions").fetchone()[0]
            self.assertEqual(mode.lower(), "wal")
            self.assertIsNone(pending)
            self.assertNotIn("positions", state)
            self.assertNotIn("versions", state)
            self.assertEqual(pos_count, 4096)
            self.assertEqual(ver_count, 8192)
            if os.name == "nt" and state.get("key_protection") == "dpapi":
                self.assertGreater(len(bytes.fromhex(state["key"])), 32)

            # Reopen and verify persistence across process/session restart.
            with DurableORAM(private, bucket) as reopened:
                self.assertEqual(reopened.access(0)[0], b"block-0000".ljust(64, b"."))
                self.assertEqual(reopened.access(29)[0], b"block-0029".ljust(64, b"."))

            # Verify graceful DPAPI fallback to raw key storage.
            p_raw, b_raw = Path(root) / "client-raw", Path(root) / "tree-raw.db"
            with patch("chimera_tp.platform.frontier.oram_store._dpapi_protect", return_value=None):
                with DurableORAM(p_raw, b_raw, count=16, block_bytes=8) as s_raw:
                    s_raw.access(3, b"fallback")
            with closing(sqlite3.connect(p_raw / "oram-client.sqlite3")) as db:
                raw_state = json.loads(db.execute("SELECT state FROM client WHERE id=1").fetchone()[0])
            self.assertEqual(raw_state["key_protection"], "raw")
            self.assertEqual(len(bytes.fromhex(raw_state["key"])), 32)
            self.assertEqual(DurableORAM(p_raw, b_raw).access(3)[0], b"fallback")

            # Verify concurrent multi-client sessions share WAL updates safely.
            p_mc, b_mc = Path(root) / "client-mc", Path(root) / "tree-mc.db"
            with DurableORAM(p_mc, b_mc, count=32, block_bytes=8) as c1, DurableORAM(p_mc, b_mc) as c2:
                def writer(cli, start):
                    for k in range(start, start + 6):
                        cli.access(k, f"mc{k:06d}".encode())
                with ThreadPoolExecutor(2) as pool:
                    f1 = pool.submit(writer, c1, 0)
                    f2 = pool.submit(writer, c2, 6)
                    f1.result(timeout=15)
                    f2.result(timeout=15)
                for k in range(12):
                    self.assertEqual(c1.access(k)[0], f"mc{k:06d}".encode())

            # Verify legacy v1 JSON checkpoint DB migrates cleanly to normalized v2 tables.
            p_v1, b_v1 = Path(root) / "client-v1", Path(root) / "tree-v1.db"
            p_v1.mkdir()
            legacy_oram = PathORAM(16, 8, backend=SqliteTree(b_v1))
            legacy_oram.access(5, b"legacy01")
            with closing(sqlite3.connect(p_v1 / "oram-client.sqlite3")) as db:
                db.execute("CREATE TABLE client(id INTEGER PRIMARY KEY, state TEXT, pending TEXT)")
                db.execute("INSERT INTO client VALUES(1, ?, NULL)", (json.dumps(legacy_oram.checkpoint()),))
                db.commit()
            with DurableORAM(p_v1, b_v1) as migrated:
                self.assertEqual(migrated.access(5)[0], b"legacy01")
                migrated.access(6, b"migrated")
            self.assertEqual(DurableORAM(p_v1, b_v1).access(6)[0], b"migrated")

            # Verify instance-level backend.read/write overrides are honored (not bypassed by fast path).
            p_ov, b_ov = Path(root) / "client-ov", Path(root) / "tree-ov.db"
            with DurableORAM(p_ov, b_ov, count=16, block_bytes=8) as ov_store:
                reads, writes = [], []
                orig_read, orig_write = ov_store.backend.read, ov_store.backend.write
                ov_store.backend.read = lambda path: (reads.append(list(path)), orig_read(path))[1]
                ov_store.backend.write = lambda path, vals: (writes.append(list(path)), orig_write(path, vals))[1]
                ov_store.access(2, b"override")
                self.assertEqual(len(reads), 1)
                self.assertEqual(len(writes), 1)
                self.assertEqual(ov_store.access(2)[0], b"override")
                self.assertEqual(len(reads), 2)
                self.assertEqual(len(writes), 2)


class LocallyRepairableTests(unittest.TestCase):
    def test_every_single_shard_and_each_node_loss(self):
        for groups, dimension in [(3, 2), (6, 8), (9, 12)]:
            code = Diamond(groups=groups, k=dimension)
            data = bytes(range(dimension))
            word = code.encode(data)
            for i in range(code.n):
                reads = []
                def lookup(index):
                    reads.append(index)
                    return word[index]
                self.assertEqual(code.repair(i, lookup), word[i])
                self.assertEqual(len(set(reads)), 2)
                self.assertTrue(all(index != i and index//3 == i//3 for index in reads))
            for node in range(3):
                retained = {i:x for i,x in enumerate(word) if (i//3)%3 != node}
                self.assertEqual(code.recover(retained), data)

    def test_six_errors_bad_crc_and_budget(self):
        code, message = Diamond(), b"12345678"
        word = bytearray(code.encode(message))
        for pos, value in zip((1,4,6,9,13,16), (37,18,241,84,3,198)):
            word[pos] ^= value
        decoded = code.list_decode(bytes(word), 6, crc32(message))
        self.assertEqual(decoded["data_hex"], message.hex())
        self.assertLessEqual(decoded["trials"], 512)
        self.assertGreater(6, (code.n - code.k)//2)
        self.assertFalse(code.list_decode(bytes(word), 6, crc32(message)^1)["ok"])
        self.assertEqual(code.list_decode(bytes(word), 6, crc32(message), max_trials=2)["reason"],
                         "enumeration_budget")
        with self.assertRaises(ValueError):
            code.recover({0:32})
        with self.assertRaises(KeyError):
            code.repair(0, {}.__getitem__)


if __name__ == "__main__":
    unittest.main()
