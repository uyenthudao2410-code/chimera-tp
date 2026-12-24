"""Regression tests for exact-source Nano comparisons and forged page receipts."""
from hashlib import sha256
import json

import pytest

from scripts.verify_nano_projection import server
from scripts.verify_nano_zoom import measure, read_pages


def test_zoom_comparison_reaches_same_bytes_without_storing_source(tmp_path):
    file = tmp_path / "work.py"
    lines = ["def render(value):", "    # private-source-marker"]
    lines.extend("    value += 20" for _ in range(760))
    lines.extend(["    if show_label:", "        return format_label(value)", "    return value"])
    lines.extend(["", "def short():", "    return 'café'"])
    file.write_bytes(b"\xef\xbb\xbf" + "\r\n".join(lines).encode())
    with server(0, [file]) as port:
        long = measure(port, file, "render", "show_label")
        short = measure(port, file, "short")
        with pytest.raises(RuntimeError, match="Empty or incomplete map"):
            measure(port, file, "render", "no_such_label")
    assert long["sha256"] == sha256(file.read_bytes()).hexdigest()
    assert long["selected_source"]["range"] == [763, 764]
    assert long["zoom_calls_to_target"] == 2 < long["reference_calls_to_target"]
    assert long["zoom_rpc_to_target"] < long["reference_rpc_to_target"]
    assert short["zoom_calls_to_target"] == 1 and short["reference_calls_to_target"] == 3
    # The wire format includes the operation name and timing. Only the decoded
    # content, source range and number of source pages must match exactly.
    for key in ("range", "pages", "content_bytes", "source_match"):
        assert short["selected_source"][key] == short["reference_source"][key]
    assert short["selected_source"]["content_bytes"] == len("\n".join(lines[-2:]).encode())
    assert short["zoom_rpc_to_target"] < short["reference_rpc_to_target"]
    assert "private-source-marker" not in json.dumps([long, short])


def test_page_validation_checks_byte_cursor_and_split_line_endpoints():
    lines = ["zero", "éclair", "end"]
    contents = ["éc", "lair\n", "end"]
    chunks = [part.encode() for part in contents]
    size = sum(map(len, chunks))
    pages = {}
    position = 0
    for part, span in zip(chunks, [(2, 2, False, True), (2, 3, True, True), (3, 3, False, False)]):
        next_pos = position + len(part)
        row = {
            "kind": "source_lines", "start_line": 2, "end_line": 3,
            "content": part.decode(), "offset": position, "view_bytes": size,
            "next_offset": next_pos if next_pos < size else None,
            "complete": False, "truncated": True,
            "page": dict(zip(("start", "end", "left_cut", "right_cut"), span)),
        }
        pages[position] = (row, {"rpc_bytes": 100})
        position = next_pos

    def fetch(*, offset):
        return pages[offset]

    result = read_pages(fetch, pages[0], {}, lines, 2)
    assert result["through_target"] == {"rpc_bytes": 200, "pages": 2, "content_bytes": 8}
    assert result["pages"] == 3 and result["rpc_bytes"] == 300
    row = pages[0][0]
    for change, error in (
        ({"offset": 1}, "incorrect page bytes"),
        ({"content": "ec"}, "incorrect page bytes"),
        ({"next_offset": 2}, "Inconsistent continuation"),
        ({"complete": True}, "Inconsistent continuation"),
        ({"page": {**row["page"], "right_cut": False}}, "Incorrect line receipt"),
    ):
        with pytest.raises(RuntimeError, match=error):
            read_pages(fetch, ({**row, **change}, pages[0][1]), {}, lines)
