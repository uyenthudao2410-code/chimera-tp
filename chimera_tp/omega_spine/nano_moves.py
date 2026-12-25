"""Match substantial, verbatim line runs across diff hunks without interpreting code."""
from __future__ import annotations

from collections import Counter


def exact_runs(blocks):
    # Only a line that occurs once on each side may anchor a candidate.
    # A payload can move between distinct wrappers, or span fragments that
    # are not parseable code. Never equate this evidence with AST equality.
    positions = {}
    counts = Counter()
    chunks = []
    for sign, path, start, text in blocks:
        lines = text.split("\n")
        chunks.append((sign, path, start, lines))
        for j, line in enumerate(lines):
            if len(line) < 16 or not line.strip():
                continue
            if sign == "-":
                counts[line] += 1
            elif line not in positions:
                positions[line] = len(chunks) - 1, j
            else:
                positions[line] = None

    for sign, origin, first, lines in chunks:
        if sign != "-" or len(lines) < 32:
            continue
        for i, line in enumerate(lines):
            location = positions.get(line)
            if not location or counts[line] != 1:
                continue
            idx, j = location
            _, target, second, added = chunks[idx]
            if origin == target:
                continue
            # Expand across blank and repeated lines only where both copies
            # match exactly. Consume matched anchors, including short runs,
            # to bound work on repeated style or data sections.
            a, b = i, j
            while a and b and lines[a - 1] == added[b - 1]:
                a -= 1
                b -= 1
            end = i + 1
            while end < len(lines) and j + end - i < len(added) and lines[end] == added[j + end - i]:
                end += 1
            for pos in range(i, end):
                positions.pop(lines[pos], None)
            length = end - a
            if length >= 32:
                size = len("\n".join(lines[a:end]).encode())
                if size >= 1024:
                    yield {"from": f"{origin}:{first + a}", "to": f"{target}:{second + b}",
                           "lines": length, "bytes_lf": size}
