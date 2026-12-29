"""Bound the cost of X-Ray spill writes without weakening source proofs."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import unittest
from unittest.mock import patch

from chimera_tp.omega_spine import source_blocks as blocks


class MeasuredFile(io.BytesIO):
    def __init__(self):
        super().__init__()
        self.writes = []

    def write(self, data):
        self.writes.append(len(data))
        return super().write(data)


class SnapshotSpillTests(unittest.TestCase):
    def new_pool(self, backing):
        with patch.object(blocks, "TemporaryFile", return_value=backing):
            pool = blocks.SourceBlocks()
        self.addCleanup(backing.close)
        return pool

    def test_unique_small_files_coalesce_without_changing_offsets_or_sha(self):
        backing = MeasuredFile()
        pool = self.new_pool(backing)
        payloads = [i.to_bytes(4, "big") + b"z" * (8191 + i) for i in range(158)]
        payloads.extend([payloads[4], b"", payloads[0], b"x" * blocks.BLOCK_BYTES * 5 + b"end"])
        captured = []
        for data in payloads:
            digest = hashlib.sha256()
            captured.append(pool.capture(io.BytesIO(data), content_hash=digest))
            self.assertEqual(digest.digest(), hashlib.sha256(data).digest())
        pool.finish()
        self.assertLess(len(backing.writes), 12)
        self.assertLessEqual(max(backing.writes), 4 * blocks.BLOCK_BYTES)
        self.assertEqual(captured[4].blocks, captured[158].blocks)
        self.assertEqual(captured[0].blocks, captured[160].blocks)
        self.assertEqual(sum(backing.writes), sum(map(len, payloads[:158])) + blocks.BLOCK_BYTES + 3)
        with ThreadPoolExecutor(max_workers=3) as workers:
            readers = workers.map(lambda item: b"".join(pool.chunks(item)), reversed(captured))
            self.assertEqual(list(readers), payloads[::-1])

    def test_short_final_write_or_flush_failure_aborts_before_publication(self):
        for fault in ("short", "flush"):
            with self.subTest(fault=fault):
                backing = MeasuredFile()
                pool = self.new_pool(backing)
                pool.capture(io.BytesIO(b"tiny partial block"))
                if fault == "short":
                    backing.write = lambda data: len(data) - 1
                else:
                    backing.flush = unittest.mock.Mock(side_effect=OSError("no space"))
                with self.assertRaises(OSError):
                    pool.finish()

    def test_full_buffer_write_failure_stops_construction(self):
        backing = MeasuredFile()
        pool = self.new_pool(backing)
        backing.write = lambda data: 0
        payload = b"".join(bytes([i]) * blocks.BLOCK_BYTES for i in range(5))
        with self.assertRaises(OSError):
            pool.capture(io.BytesIO(payload))

    def test_duplicate_and_empty_only_tail_never_extend_the_file(self):
        backing = MeasuredFile()
        pool = self.new_pool(backing)
        initial = pool.capture(io.BytesIO(b"a"))
        second = pool.capture(io.BytesIO(b"a"))
        empty = pool.capture(io.BytesIO(b""))
        pool.finish()
        pool.finish()
        self.assertEqual(backing.writes, [1])
        self.assertEqual(initial.blocks, second.blocks)
        self.assertEqual(b"".join(pool.chunks(empty)), b"")
