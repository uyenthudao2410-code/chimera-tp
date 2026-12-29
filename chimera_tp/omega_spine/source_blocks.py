"""Store immutable source blocks in a private, automatically closed temporary file per snapshot."""

from __future__ import annotations

from array import array
from collections.abc import Iterator
from hashlib import sha256
import re
from tempfile import SpooledTemporaryFile, TemporaryFile
import threading
import weakref
import zlib
from typing import BinaryIO, NamedTuple


BLOCK_BYTES = 64 * 1024
_WRITE_BATCH = 4 * BLOCK_BYTES
_WORD = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_"
_SPACE = b" \t\n\r\v\f"


def declaration_hint(raw: bytes, name: bytes, pattern: re.Pattern[bytes], span: int) -> bool:
    """Search around exact occurrences of a declaration's last literal.

    Both callers use a keyword of at most nine bytes, arbitrary whitespace,
    up to span intervening bytes and a final word boundary. In the type
    pattern an optional 'struct' or 'class' is itself a valid first keyword.
    Search the original bytes so start offsets never change word boundaries.
    """
    if not name or name[-1] not in _WORD:
        return pattern.search(raw) is not None
    cursor = 0
    for _ in range(64):
        pos = raw.find(name, cursor)
        if pos == -1:
            return False
        cursor = pos + 1
        end = pos + len(name)
        # A regex endpos synthesizes a word boundary. Confirm the real one.
        if end < len(raw) and raw[end] in _WORD:
            continue
        start = max(0, pos - span)
        while start and raw[start - 1] in _SPACE:
            start -= 1
            if pos - start > 1024:
                return pattern.search(raw) is not None
        if pattern.search(raw, max(0, start - 9), end):
            return True
    # Dense or overlapping names favor one pass through the original regex.
    return pattern.search(raw) is not None


class PackedOutlineText:
    """Immutable Unicode text indexed by character offset, with bounded resident storage."""

    block_chars = 64 * 1024
    spool_bytes = 128 * 1024
    _unusual_break = re.compile(r"[\v\f\x1c-\x1e\x85\u2028\u2029]|\r(?!\n)")

    def __init__(self, text: str) -> None:
        self.length = len(text)
        self.has_standard_lines = self._unusual_break.search(text) is None
        self._offsets = array("Q", [0])
        self._lock = threading.Lock()
        self._file = SpooledTemporaryFile(max_size=self.spool_bytes, mode="w+b")
        self._close = weakref.finalize(self, self._file.close)
        try:
            for start in range(0, self.length, self.block_chars):
                chunk = text[start : start + self.block_chars].encode("utf-8")
                packed = zlib.compress(chunk, level=1)
                if self._file.write(packed) != len(packed):
                    raise OSError("short write while storing an outline")
                self._offsets.append(self._file.tell())
        except BaseException:
            self._close()
            raise

    @property
    def packed_bytes(self) -> int:
        return self._offsets[-1]

    def read(self, start: int = 0, stop: int | None = None) -> str:
        start = max(0, start)
        stop = self.length if stop is None else min(stop, self.length)
        if stop <= start:
            return ""
        parts = []
        first = start // self.block_chars
        last = (stop - 1) // self.block_chars
        with self._lock:
            self._file.seek(self._offsets[first])
            for idx in range(first, last + 1):
                count = self._offsets[idx + 1] - self._offsets[idx]
                packed = self._file.read(count)
                if len(packed) != count:
                    raise OSError("incomplete packed outline")
                chars = zlib.decompress(packed).decode("utf-8")
                base = idx * self.block_chars
                parts.append(chars[max(0, start - base) : stop - base])
        return "".join(parts)


class Extent(NamedTuple):
    offset: int
    size: int


class BlockSource:
    # A later snapshot can retain an immutable block list without retaining
    # the entire earlier file inventory. Last reader releases the backing file.
    __slots__ = ("size", "blocks", "owner")

    def __init__(self, size: int, blocks: tuple[Extent, ...], owner: SourceBlocks) -> None:
        self.size = size
        self.blocks = blocks
        self.owner = owner


class SourceBlocks:
    """Deduplicate identical blocks across files. No project path is used for temporary storage."""

    def __init__(self) -> None:
        self._file = TemporaryFile(mode="w+b")
        self._close = weakref.finalize(self, self._file.close)
        self._extents: dict[bytes, Extent] = {}
        self._read_lock = threading.Lock()
        # Only the single constructing writer uses this buffer. Keep the
        # normal read buffer small for the lifetime of each retained pool.
        self._pending = bytearray()
        self._offset = 0

    def _flush_batch(self) -> None:
        if self._pending:
            if self._file.write(self._pending) != len(self._pending):
                raise OSError("short write while capturing source")
            self._pending.clear()

    def capture(self, stream: BinaryIO, *, content_hash=None) -> BlockSource:
        """Runs only while constructing the snapshot, before concurrent readers see it."""
        blocks = []
        size = 0
        while chunk := stream.read(BLOCK_BYTES):
            if content_hash is not None:
                content_hash.update(chunk)
            digest = sha256(chunk).digest()
            extent = self._extents.get(digest)
            if extent is None:
                if len(self._pending) + len(chunk) > _WRITE_BATCH:
                    self._flush_batch()
                extent = Extent(self._offset, len(chunk))
                self._pending.extend(chunk)
                self._offset += len(chunk)
                self._extents[digest] = extent
            blocks.append(extent)
            size += len(chunk)
        return BlockSource(size, tuple(blocks), self)

    def finish(self) -> None:
        # The snapshot can only be published after both flushes succeed.
        self._flush_batch()
        self._file.flush()
        self._extents.clear()

    def chunks(self, source: BlockSource) -> Iterator[bytes]:
        for offset, size in source.blocks:
            with self._read_lock:
                self._file.seek(offset)
                data = self._file.read(size)
            if len(data) != size:
                raise OSError("incomplete source snapshot")
            yield data

    def first_group(self, source: BlockSource, groups: tuple[tuple[bytes, ...], ...]) -> int | None:
        """Read the spill once. Later blocks can still beat a lower-priority hit."""
        best = next((i for i, terms in enumerate(groups) if b"" in terms), None)
        candidates = [(i, term) for i, terms in enumerate(groups[:best])
                      for term in terms if len(term) <= source.size]
        if not candidates:
            return best
        overlap = max(len(term) for _, term in candidates) - 1
        tail = b""
        for chunk in self.chunks(source):
            window = tail + chunk
            for priority, term in candidates:
                if term in window:
                    best = priority
                    candidates = [(p, t) for p, t in candidates if p < best]
                    if not candidates:
                        return best
                    overlap = max(len(t) for _, t in candidates) - 1
                    break
            tail = window[-overlap:] if overlap else b""
        return best

    def contains_any(self, source: BlockSource, needles: tuple[bytes, ...]) -> bool:
        if not needles:
            return False
        if b"" in needles:
            return True
        terms = tuple(term for term in needles if len(term) <= source.size)
        if not terms:
            return False
        overlap = max(map(len, terms)) - 1
        tail = b""
        for chunk in self.chunks(source):
            window = tail + chunk
            if any(term in window for term in terms):
                return True
            tail = window[-overlap:] if overlap else b""
        return False
