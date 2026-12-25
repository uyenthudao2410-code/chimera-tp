"""Budget regressions for the existing MCP edit paths, including Unicode and mixed EOL."""
import random
import re
import tracemalloc
from types import SimpleNamespace

import pytest

from chimera_tp.omega_spine import nano_guard
from chimera_tp.omega_spine import streamable_mcp as api
from chimera_tp.platform import kioxia_organ


def replace(source, old, new, all_matches):
    result, mode, error, candidates = api._match_and_replace_snippet(
        source, old, new, replace_all=all_matches, rel="sandbox.js")
    assert mode == "mixed_eol_exact" and error is None and candidates == []
    return result


def test_mixed_newlines_map_spans_in_order_even_if_adjacent():
    rng = random.Random(8421)
    for _ in range(3000):
        def noise():
            return "".join(rng.choices(("α", "💻", " ", "\n", "\r", "\r\n", "\u2028"), k=rng.randrange(18)))

        # Neither literal nor exclusively CRLF rewriting matches the pattern.
        blocks = ["X\r\nY\nZ", "X\nY\r\nZ"]
        text = noise() + "".join(rng.choice(blocks) + noise() for _ in range(rng.randrange(8)))
        text += "".join(blocks)
        substitute = rng.choice(("U\r\nV", "U\nV", "\r\n", "", "λ🛠", "\r"))
        all_matches = rng.choice((True, False))
        result = replace(text, "X\nY\nZ", substitute, all_matches)
        expected = re.sub(r"X\r?\nY\r?\nZ",
                          lambda _: substitute.replace("\r\n", "\n").replace("\n", "\r\n"),
                          text, count=0 if all_matches else 1)
        assert result == expected
    # Boundaries on either side of the normalized newline, including offset zero.
    assert replace("\nA\r\n\nA\r\n", "\nA\n", "B\n", True) == "B\r\nB\r\n"
    assert replace("\r\nA\r\nB\n", "\nA\nB\n", "C\n", True) == "C\r\n"
    literal, mode, *_ = api._match_and_replace_snippet(
        "\r\nA\n", "\nA\n", "B", replace_all=True, rel="case.js")
    assert (literal, mode) == ("\rB", "literal")
    assert replace("a\r\nb\nc", "a\nb\nc", "", False) == ""


def test_pain_candidate_includes_same_lines_with_mixed_encodings():
    rng = random.Random(45167)
    chars = [b"\xff", b"\xf0\x9f", b"\x98\x80", b"\0"] + [
        ch.encode() for ch in "\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029ABCDEồ💾"
    ]
    for _ in range(1500):
        data = b"".join(rng.choices(chars, k=rng.randrange(0, 360)))
        assert list(api._iter_patch_lines(data)) == data.decode(errors="ignore").splitlines()
    for ending in (b"\r\n", b"\r\xff\n", "💻\n".encode(), b"\r\r\n"):
        body = (b"1" * 8191 + ending) * 120
        assert list(api._iter_patch_lines(body)) == body.decode(errors="ignore").splitlines()


def test_large_mixed_document_does_not_allocate_one_int_per_character():
    text = "ab\r\ncd\n" * 120_000 + "A\nB\r\nC"
    tracemalloc.start()
    try:
        output = replace(text, "A\nB\nC", "D\nE", False)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert output == text[:-6] + "D\r\nE"
    assert peak < 6 * 1024**2, peak


@pytest.fixture
def patcher(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIMERA_AKASHIC_DB", str(tmp_path / "fixture.db"))
    monkeypatch.setenv("CHIMERA_CHRONO_PRECOG", "0")
    server = api.StreamableMcpServer()

    def call(edits, **options):
        return server.call_tool("chimera_atomic_patch", dict(
            repo=str(tmp_path), conversation_id="budget", edits=edits, **options))
    return call


@pytest.mark.parametrize("kind", ("literal", "line", "content", "program", "unchanged"))
def test_exact_bytes_at_each_gate_and_veto_even_without_changes(patcher, tmp_path, monkeypatch, kind):
    original = "const foo = '🍐';\r\nconst bar = 1;\n"
    expected = original if kind == "unchanged" else original.replace("🍐", "🕊")
    if kind == "program":
        # The program edit path normalizes the entire file to the first EOL convention.
        expected = expected.replace("\r\n", "\n").replace("\n", "\r\n")
    path = tmp_path / "sample.js"
    path.write_bytes(original.encode())
    edit = {
        "literal": dict(old="🍐", new="🕊"),
        "line": dict(start_line=1, end_line=1, new="const foo = '🕊';"),
        "content": dict(content=expected),
        "program": dict(regex_sub={"pattern": "🍐", "repl": "🕊"}, content="never used"),
        "unchanged": dict(old="🍐", new="🍐"),
    }[kind]
    trace = []

    def syntax(source, rel, **opts):
        trace.append(("syntax", rel, source))
        return {"ok": True}

    def findings(repo, staged, **opts):
        trace.append(("js", *next(iter(staged.items()))))
        return []

    def dispatch(name, **kwargs):
        trace.append((name, kwargs["rel_paths"], kwargs["candidate"]))
        return {"veto": True}

    monkeypatch.setattr(api, "syntax_gate_content", syntax)
    monkeypatch.setattr(nano_guard, "javascript_findings", findings)
    monkeypatch.setattr(kioxia_organ, "get_shared_kioxia_organ", lambda: SimpleNamespace(dispatch=dispatch))
    result = patcher([dict(path=path.name, **edit)], contract_gate="strict")
    assert not result["ok"] and result["stage"] == "pain_reflex_veto", result
    assert trace == [
        ("syntax", path.name, expected), ("js", path.name, expected),
        ("pain_check", [path.name], "" if kind == "unchanged" else "const foo = '🕊';"),
    ]
    assert path.read_bytes() == original.encode()


def test_mixed_sources_must_not_bypass_rejection_or_write_other_files(patcher, tmp_path):
    js = tmp_path / "sample.js"
    js.write_bytes("const a = '💬';\n".encode())
    before = js.read_bytes()
    py = tmp_path / "check.py"
    bad = [
        dict(path=js.name, old="💬", new="λ"),
        dict(path=py.name, content="def invalid(:\n    pass\n"),
    ]
    receipt = patcher(bad)
    assert not receipt["ok"] and receipt["stage"] == "syntax_gate"
    assert js.read_bytes() == before and not py.exists()
    good = patcher([bad[0], dict(path=py.name, content="def valid():\n    pass\n")], dry_run=True)
    assert good["ok"] and not good["written"]
    assert js.read_bytes() == before and not py.exists()


def test_adapter_wire_parity_including_boundary_incomplete_encoding_and_missing(tmp_path):
    import json

    data = "a" * 65535 + "\r\n💾\u2028\0\x7f\t'\"\\ \n" + ("tada\r\nừ" * 93000)
    (tmp_path / "và.js").write_bytes(data.encode("utf8"))
    (tmp_path / "bad.js").write_bytes(b"a" * 165000 + b"\xff")
    (tmp_path / "big.js").write_bytes(b"A" * (nano_guard._MAX_FILE + 1))
    staged = {"và.js": data, "bad.js": "let b = 1", "big.js": "xyz", "gone.ts": "",
              "../uncertain.js": "0", "empty.js": "\ud800", "mixed.js": "\r\n\r\n"}
    expected = [dict(file=k, source=v, before=nano_guard._baseline(tmp_path, k)) for k, v in staged.items()]
    assert [x["before"] for x in expected] == [data, None, None, "", None, "", ""]
    assert nano_guard._adapter_payload(tmp_path, staged) == json.dumps(expected).encode()
    assert nano_guard._adapter_payload(tmp_path, {}) == b"[]"


def test_large_js_adapter_temporary_memory_is_bounded(tmp_path):
    data = ("const text = 'A';\r\n" * 39000) + "/* 𐐀 */\n"
    staged = {"x.js": data, "y.js": data}
    for name in staged:
        (tmp_path / name).write_bytes(data.encode())
    tracemalloc.start()
    try:
        payload = nano_guard._adapter_payload(tmp_path, staged)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < len(payload) + 4 * 1024**2, (peak, len(payload))


def test_node_check_sees_exact_utf8_and_file_is_cleaned_on_failure(monkeypatch):
    from pathlib import Path
    from chimera_tp.omega_spine import precog_tournament

    captured = []
    source = "//" + "k" * 65533 + "\r\n// 🌍\r\nlet a = 1;\n"

    def child(argv, **kwargs):
        assert argv[1] == "--check"
        path = Path(argv[-1])
        captured.append((path, path.read_bytes()))
        raise RuntimeError("synthetic interrupted check")

    monkeypatch.setattr(precog_tournament.shutil, "which", lambda _: "node")
    with pytest.raises(RuntimeError, match="interrupted check"):
        api.syntax_gate_content(source, "m.js", iron_cage=SimpleNamespace(spawn_caged=child))
    assert len(captured) == 1 and captured[0][1] == source.encode()
    assert not captured[0][0].exists()


def test_real_javascript_syntax_location_matches_original_crlf_lines():
    import shutil

    if not shutil.which("node"):
        pytest.skip("requires Node")
    source = "// 🌍\r\nlet a = 42;\r\nconst notValid = ;\r\n"
    result = api.syntax_gate_content(source, "mod.mjs")
    assert not result["ok"]
    assert result["diagnostics"][0]["code"] == "JS_SYNTAX"
    assert result["diagnostics"][0]["line"] == 3
