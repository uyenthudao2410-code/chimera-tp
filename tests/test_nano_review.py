"""Read-only, file-backed evidence for test failures and review."""
import hashlib
import json
import os

import pytest

from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer


@pytest.mark.parametrize("kind", ["test", "diff", "json"])
def test_post_tool_output_uses_existing_raw_capture(tmp_path, monkeypatch, kind):
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime

    monkeypatch.setenv("CHIMERA_AKASHIC_DB", str(tmp_path / "isolated.db"))
    monkeypatch.setenv("CHIMERA_BIRTH_TIME_DIET", "1")
    monkeypatch.setenv("CHIMERA_NANO_OUTPUT", "1")
    monkeypatch.setenv("CHIMERA_SSD_GUILLOTINE", "0")
    text = {
        "test": "ok 1 - bình thường\n" * 750 + "not ok 2 - oops\nexpected: 12\nactual: 1\n# fail 1",
        "diff": "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1,2000 @@\n-one\n" + "+two\n" * 2000,
        "json": json.dumps({"numbers": list(range(2200))}),
    }[kind]
    code = 1 if kind == "test" else 0
    runtime = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)
    try:
        monkeypatch.setattr(runtime.hooks, "_get_mnemosyne", lambda: None)
        event = {"conversationId": "test", "cwd": str(tmp_path), "stdout": text, "exitCode": code,
                 "toolCall": {"name": "shell", "arguments": {"command": "local test"}}}
        view = runtime.hooks.handle_event("post_tool_use", event, strict_wire=False)["output_diet"]
        receipt = json.loads(view["digest"])
        assert view["compacted_bytes"] == len(view["digest"].encode()) <= 1500
        assert receipt["kind"] == kind and receipt["exit_code"] == code
        assert receipt["raw_ref"] == view["raw_ref_id"]
        assert runtime.hooks.get_ephemeral_raw_output(receipt["raw_ref"])["full_text"] == text
        assert receipt["raw_bytes"] == view["raw_bytes"] == len(text.encode())
        if kind == "test":
            assert "oops" in receipt["cases"][0] and "12" in receipt["assertions"][0]
        if kind == "diff":
            assert receipt["hunks"] == receipt["files"] == 1
        monkeypatch.setenv("CHIMERA_NANO_OUTPUT", "0")
        fallback = runtime.hooks.handle_event("post_tool_use", event, strict_wire=False)["output_diet"]
        assert fallback["digest"] != view["digest"]
    finally:
        runtime.close()


def test_post_tool_no_truncated_recall_and_no_untrusted_verdict():
    from chimera_tp.omega_spine.nano_review import summarize_post_tool
    from chimera_tp.omega_spine.hook_router import _build_deterministic_json_digest

    data = json.dumps({"access_token": "marked", "padding": "a" * 9000})
    assert summarize_post_tool(data, "raw", 0, json_preview=_build_deterministic_json_digest) is None
    for text, ref, code in [
        ("# tests 10\n".ljust(8192), "ref", 0), ("# tests 10\n".ljust(8193), "", 0),
        ("# tests 10\n".ljust(8193), "ref", None), ("x\n" * 10000, "ref", 1),
        ("# tests 10\n".ljust(262145), "ref", 0), ("☀" * 100000, "ref", 0),
        ("ok" * 5000 + "\x00", "ref", 1), ("# tests 10\n".ljust(8193), "ref", 1),
    ]:
        assert summarize_post_tool(text, ref, code) is None



@pytest.fixture
def probe(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIMERA_AKASHIC_DB", str(tmp_path / "unit.sqlite"))
    mcp = StreamableMcpServer()

    def run(name="nano_test_zoom", path="evidence.log", **params):
        op = dict(op=name, path=path, **params)
        reply = mcp.call_tool("chimera_xray_batch", dict(repo=str(tmp_path), ops=[op]))
        row = reply["results"][0]
        if row.get("ok"):
            assert len(json.dumps(row).encode()) <= 1500
        return row
    return run


@pytest.mark.parametrize("log, signal", [
    ("✖ only bad (9ms)\nAssertionError [ERR_ASSERTION]\n+ actual - expected\n+ cat\n- dog\nℹ fail 1", "cat"),
    ("not ok 1 - wrong\n  ---\n  expected: 'PASS'\n  actual: 'FAIL'\n  ...\n# fail 1", "PASS"),
    ("E   assert 3 == 4\nE     + 3\nFAILED tests/test_sample.py::test_two - assert 3 == 4\n1 failed", "test_two"),
    ("Failed Project.Tests.Smoke [14 ms]\n  Expected: 42\n  Actual: 21\nFailed! - Failed: 1", "42"),
    ("obj/Foo.cs(2,7): error CS0103: Invalid identifier\nBuild FAILED.\n 1 Error(s)", "CS0103"),
])
def test_failure_signals_keep_receipt_and_frames(tmp_path, probe, log, signal):
    body = ("✔ ok café\n" * 600 + log + "\n" + "    at main (a.js:2:4)\n" * 18).encode()
    path = tmp_path / "evidence.log"
    path.write_bytes(body)
    data = probe(exit_code=1)
    assert data["ok"] and data["status"] == "failed"
    assert data["raw_ref"] == hashlib.sha256(body).hexdigest()
    assert signal in json.dumps(data) and data["omitted_lines"] > 500
    assert 0 < len(data["stack"]) <= 12
    assert data["raw_bytes"] == len(body)
    assert path.read_bytes() == body


def test_recall_requires_digest_and_never_uses_stale_or_cross_root(tmp_path, probe):
    body = ("chữ 𝄞\r\n" * 555 + "\r\n").encode()
    path = tmp_path / "evidence.log"
    path.write_bytes(body)
    data = probe()
    assert data["status"] == "unknown"
    assert not probe(offset=0)["ok"]
    assert not probe(offset=3, raw_ref=data["raw_ref"])["ok"]
    assert not probe(exit_code=True)["ok"]
    assert not probe(path="../evidence.log")["ok"]
    output, offset = b"", 0
    while offset is not None:
        page = probe(offset=offset, raw_ref=data["raw_ref"])
        output += page["content"].encode()
        offset = page["next_offset"]
    assert output == body
    path.write_bytes(body[:-1] + b"X")
    assert not probe(offset=0, raw_ref=data["raw_ref"])["ok"]
    assert probe(exit_code=0)["status"] == "passed"
    path.write_text("ERROR dangerous\x1b[31m\n" + "𝄞" * 20000, encoding="utf8")
    assert probe(exit_code=0)["status"] == "conflict"
    assert not probe(path="nonesuch")["ok"]


def test_limit_survives_long_lines_and_no_false_positives(tmp_path, probe):
    path = tmp_path / "evidence.log"
    path.write_text("✔ handles failed requests and Error\nℹ fail 0\nℹ pass 33\n", encoding="utf8")
    assert probe(exit_code=0)["status"] == "passed"
    path.write_text(("E    " + '𝄞"\\' * 128 + "\n") * 4000, encoding="utf8")
    result = probe(exit_code=1)
    assert result["omitted_lines"] > 3900 and result["signals"]
    path.write_bytes(b"x" * (4 * 1024 * 1024 + 1))
    assert not probe()["ok"]
    path.write_bytes(b"\x00fail")
    assert not probe()["ok"]


def moved(old, new, ext="py"):
    a, b = old.splitlines(), new.splitlines()
    return "\n".join([
        f"diff --git a/x.{ext} b/x.{ext}", f"--- a/x.{ext}", f"+++ b/x.{ext}",
        f"@@ -2,{len(a)} +1,0 @@", *["-" + x for x in a],
        f"diff --git a/y.{ext} b/y.{ext}", f"--- a/y.{ext}", f"+++ b/y.{ext}",
        f"@@ -2,0 +3,{len(b)} @@", *["+" + x for x in b],
    ]) + "\n"


@pytest.mark.parametrize("extension, old, new", [
    ("py", "def f(x):\n    return x + 1", "def f(x):\n    return (x+1) # keep"),
    ("js", "function f(x) { return x + 1 }", "function f(x){return (x+1);}"),
    ("ts", "function f(x: number) { return x + 1 }", "function f(x: number){return x+1;}"),
])
def test_syntax_moves_ignore_spacing_but_not_literals(tmp_path, probe, extension, old, new):
    if extension != "py" and not os.environ.get("CHIMERA_NANO_JS_ADAPTER"):
        pytest.skip("set the local JS adapter for this test")
    path = tmp_path / "review.diff"
    path.write_text(moved(old, new, extension), encoding="utf8")
    result = probe("nano_diff_zoom", path.name)
    assert result["ok"] and result["files"] == 2
    assert result["moves"] == [{"symbol": "f", "from": "x." + extension + ":2", "to": "y." + extension + ":3"}]
    assert result["removed"] == len(old.splitlines())
    path.write_text(moved(old, new.replace("1", "2"), extension), encoding="utf8")
    assert probe("nano_diff_zoom", path.name)["moves"] == []


def test_ambiguous_partial_or_binary_diffs_are_never_promoted(tmp_path, probe):
    path = tmp_path / "review.diff"
    body = "def f(x):\n    return x + 1"
    sample = moved(body, body)
    for text in (sample + sample, moved("def f(", "def f("),
                 "diff --git a/x b/x\nBinary files a/x and b/x differ\n"):
        path.write_text(text, encoding="utf8")
        result = probe("nano_diff_zoom", path.name)
        assert result["ok"] and result["moves"] == []
    path.write_text("unaudited text", encoding="utf8")
    assert not probe("nano_diff_zoom", path.name)["ok"]


@pytest.mark.parametrize("content", [
    "const PRIVATE_DATA = 23;",
    "--- a/x\n+++ b/x\n",
    "diff --git a/x b/x\n",
    "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n",
    "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\ndiff --git a/y b/y\n",
])
def test_diff_input_error_is_actionable_without_echoing_source(tmp_path, probe, content):
    path = tmp_path / "source.js"
    path.write_text(content, encoding="utf8")
    reply = probe("nano_diff_zoom", path.name)
    assert not reply["ok"]
    assert "unified diff" in reply["error"] and "nano_zoom" in reply["error"]
    assert "PRIVATE_DATA" not in json.dumps(reply)


def test_git_metadata_only_and_extensionless_patch_are_valid(tmp_path, probe):
    path = tmp_path / "stdout.log"
    path.write_bytes(b"diff --git a/x b/y\nsimilarity index 100%\nrename from x\nrename to y\n"
                     b"diff --git a/z b/z\nold mode 100644\nnew mode 100755\n"
                     b"diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n-a\n+b\n")
    reply = probe("nano_diff_zoom", path.name)
    assert reply["ok"] and reply["files"] == 3 and reply["hunks"] == 1


def test_pass_names_and_repeated_teardown_errors(tmp_path, probe):
    path = tmp_path / "evidence.log"
    path.write_text("✔ retries non-400 errors\nok 2 - recognizes 7 failed attempts\n"
                    "ℹ tests 2\nℹ pass 2\nℹ fail 0\n", encoding="utf8")
    success = probe(exit_code=0)
    assert success["status"] == "passed" and len(success["summary"]) == 3
    path.write_text("_ Example.test_first _\n" + "E   RuntimeError: repetition\n" * 9000 +
                    "_ Example.test_second _\nE   ValueError: final\n2 failed, 7 passed\n", encoding="utf8")
    failure = probe(exit_code=1)
    assert len(failure["cases"]) == 2 and "test_second" in failure["cases"][1]
    assert len(failure["signals"]) == 2 and "2 failed" in failure["summary"][0]
    path.write_text("9 passed, 1 failed in 0.55s\n", encoding="utf8")
    assert probe(exit_code=0)["status"] == "conflict"


def test_distinguishes_exact_text_from_declaration_moves(tmp_path, probe):
    path = tmp_path / "style.diff"
    content = "\n".join(f"  .selector-{i} {{ font-size: {i}px; }}" for i in range(5500))
    before = "<style>\n" + content + "\n</style>"
    after = "// extracted\nexport const theme = " + chr(96) + "\n" + content + "\n" + chr(96) + ";"
    sample = moved(before, after, "js")
    path.write_bytes(sample.replace("\n", "\r\n").encode())
    data = probe("nano_diff_zoom", path.name)
    assert data["moves"] == []
    assert data["exact_runs"] == [dict(lines=5500, bytes_lf=len(content.encode()),
                                      **{"from": "x.js:3", "to": "y.js:5"})]
    path.write_text(sample + sample, encoding="utf8")
    assert probe("nano_diff_zoom", path.name)["exact_runs"] == []
    path.write_text(moved(before, after.replace("selector-", "new-"), "js"), encoding="utf8")
    assert probe("nano_diff_zoom", path.name)["exact_runs"] == []


def test_malformed_hunk_after_binary_file(tmp_path, probe):
    path = tmp_path / "bad.diff"
    diff = "diff --git a/x b/x\nBinary files a/x and b/x differ\n"
    diff += "diff --git a/y b/y\n--- a/y\n+++ b/y\n@@ -1 +1 @@\n-a\n+b\n+overflow\n"
    path.write_text(diff, encoding="utf8")
    assert not probe("nano_diff_zoom", path.name)["ok"]


@pytest.mark.skipif(not os.environ.get("CHIMERA_NANO_JS_ADAPTER"), reason="local adapter required")
def test_keeps_observable_tagged_template_spelling(tmp_path, probe):
    path = tmp_path / "tag.diff"
    old = "function f(){return tag" + chr(96) + r"\u0061" + chr(96) + ";}"
    path.write_text(moved(old, old.replace(r"\u0061", "a"), "js"), encoding="utf8")
    data = probe("nano_diff_zoom", path.name)
    assert not data["unparsed_blocks"] and not data["moves"]


@pytest.mark.parametrize("exit_code", [0, 1])
def test_iron_cage_opt_in_preserves_verdict_and_no_persistent_ref(tmp_path, monkeypatch, exit_code):
    import sys
    monkeypatch.setenv("CHIMERA_AKASHIC_DB", str(tmp_path / "unit.sqlite"))
    mcp = StreamableMcpServer()
    header = "FAILED tests/module.py::test_earliest" if exit_code else "ok 1 - success"
    program = tmp_path / "run.py"
    program.write_text(
        f"print({header!r})\nprint('abc\\n' * 2000)\n"
        f"print('1 {'failed' if exit_code else 'passed'}')\nraise SystemExit({exit_code})\n", encoding="utf8")
    params = dict(repo=str(tmp_path), cmd=f'"{sys.executable}" -B run.py',
                  offload="local", auto_harvest=False, auto_shadow=False)
    ordinary = mcp.call_tool("chimera_commit_verify", params)
    assert "nano_test_zoom" not in ordinary
    assert ordinary["stdout"] and "test_earliest" not in ordinary["stdout"]
    data = mcp.call_tool("chimera_commit_verify", dict(params, nano_test_zoom=True))
    summary = data["nano_test_zoom"]
    assert not summary["recall"] and "raw_ref" not in summary and len(json.dumps(summary).encode()) <= 1500
    assert data["output_summarized"] and not data["stdout"]
    assert summary["status"] == ("failed" if exit_code else "passed")
    assert summary["verify_ok"] == data["ok"] == ordinary["ok"] == (exit_code == 0)
    assert data["exit_code"] == ordinary["exit_code"] == exit_code
    if exit_code:
        assert "test_earliest" in summary["cases"][0]
    assert "nano_test_zoom" not in mcp.call_tool("chimera_commit_verify", params)


@pytest.mark.parametrize("kind", ["test", "diff"])
def test_isolated_reader_matches_mcp_from_an_unrelated_directory(tmp_path, probe, kind):
    import subprocess
    import sys
    from pathlib import Path

    from chimera_tp.omega_spine import nano_review

    # Treat the folder holding the evidence as data. It is not an import root.
    (tmp_path / "nano_projection.py").write_text("raise RuntimeError('wrong module')\n", encoding="utf8")
    target = tmp_path / ("report." + kind)
    if kind == "diff":
        payload = moved("def join(x):\n    return x + 1", "def join(x):\n    return (x+1) # giữ")
        flags = []
        options = {}
    else:
        payload = "ok 1 - đúng\r\n" * 200 + "FAILED tests/demo.py::case\nexpected: 3\nactual: 4\n"
        flags = ["--exit-code", "1"]
        options = {"exit_code": 1}
    target.write_bytes(payload.encode())
    op = "nano_" + kind + "_zoom"
    expected = probe(op, target.name, **options)
    assert expected["ok"] and expected["raw_ref"] == hashlib.sha256(target.read_bytes()).hexdigest()
    if kind == "diff":
        assert expected["moves"][0]["symbol"] == "join"

    def invoke(*args):
        command = [sys.executable, "-I", "-B", "-S", "-X", "utf8",
                   str(Path(nano_review.__file__).resolve()), kind, target.name, *args]
        result = subprocess.run(command, cwd=tmp_path, capture_output=True, timeout=20, check=True)
        assert not result.stderr and len(result.stdout.rstrip()) <= 1500
        return json.loads(result.stdout)

    assert invoke(*flags) == expected
    page = invoke("--raw-ref", expected["raw_ref"], "--offset", "0")
    assert page == probe(op, target.name, raw_ref=expected["raw_ref"], offset=0)
    assert page["content"] and payload.startswith(page["content"])


def test_memory_view_keeps_diagnostics_if_verdict_differs():
    from chimera_tp.omega_spine.nano_review import summarize_verification

    lines = "ok 1 - test\n" * 600 + "1 passed\n"
    state = {"ok": False, "exit_code": 0, "stdout": lines[-4000:], "stderr": "changed inputs"}
    summarize_verification(state, lines, "")
    assert state["nano_test_zoom"]["status"] == "conflict"
    assert state["stderr"] == "changed inputs" and not state.get("output_summarized")
    for raw in ["\0" * 30, "a" * 1_048_577]:
        state = {"ok": True, "exit_code": 0, "stdout": raw[-4000:], "stderr": ""}
        summarize_verification(state, raw, "")
        assert state["stdout"] == raw[-4000:] and "nano_test_zoom" not in state
