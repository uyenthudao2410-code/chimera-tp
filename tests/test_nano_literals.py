"""Preserve embedded source mapping without a regex backtrack stack per byte."""
import random
import re
import tracemalloc

import pytest

from chimera_tp.omega_spine import precog_tournament as gate


def reference(text):
    lexer = re.compile(
        r"(?P<trivia>\s+|//[^\r\n\u2028\u2029]*|/\*[\s\S]*?\*/)"
        r"|(?P<string>'(?:\\(?:\r\n|[\s\S])|[^'\\])*'|\"(?:\\(?:\r\n|[\s\S])|[^\"\\])*\")"
        r"|\x60(?:\\[\s\S]|[^\x60\\])*\x60|[\w$]+|[\s\S]"
    )
    return [(match.lastgroup, match[0]) for match in lexer.finditer(text)]


def test_scanner_matches_former_literal_and_comment_semantics():
    rng = random.Random(12367)
    alphabet = ["'a'", '"b"', '["', "a\\'b", "/*", "*/", "//", "\\", "\\\\", "\x60", "a",
                " ", "'", '"', "\\\r\n", "\\\n", "\n", "\r", "\u2028", "α", "🐚", "[", "]", "$", ".join("]
    for _ in range(3000):
        text = "".join(rng.choices(alphabet, k=rng.randrange(1, 55)))
        assert [(m.lastgroup, m[0]) for m in gate._js_literal_tokens(text)] == reference(text)


@pytest.mark.parametrize("body", ["z" * 650000, "\\\\" * 325000, "🐚" * 150000],
                         ids=["ascii", "escapes", "unicode"])
def test_long_template_never_uses_proportional_backtrack_memory(body):
    source = "const x=\x60" + body + "\x60;\nconst y=['def f():', '  x=1', '  return x'].join('\\n');"
    tracemalloc.start()
    try:
        result = gate._extract_js_joined_code_arrays(source)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert result == [{"lang": "python", "elements": [(2, "def f():"), (2, "  x=1"), (2, "  return x")],
                       "joined": "def f():\n  x=1\n  return x"}]
    assert peak < 12 * 1024 * 1024


def test_escaped_literals_skip_fake_blocks_keep_real_line_and_interpret_join():
    value = "// ignore\nconst s = \x60" + r"escaped\`['def f():','  x=1','  return x'].join('\n')" + "\x60;\r\n"
    value += r'''const a=['def f():', /*x*/ '    x=1','    return x'].join('\u000a');'''
    result = gate._extract_js_joined_code_arrays(value)
    assert len(result) == 1 and result[0]["lang"] == "python"
    assert result[0]["elements"][0] == (3, "def f():")


def test_line_mappings_across_complete_and_abandoned_fragments():
    rng = random.Random(2671)
    separators = ("\r", "\n", "\r\n", "\u2028", "\u2029")
    for _ in range(600):
        fragments = ["// head", "const t = \x60one\ntwo\x60;", "const broken = ['noise', x];"]
        for i in range(2):
            fragments.extend(["const arr%d = [" % i, "'def value():' ,", "/* many\r\nlines */",
                              "'    x = 1',", "'    return x'", r"].join('\n');"])
        text = "".join(s + rng.choice(separators) for s in fragments)
        expected = [i for i, v in enumerate(re.split(r"\r\n|[\r\n\u2028\u2029]", text), 1)
                    if v.startswith("'")]
        blocks = gate._extract_js_joined_code_arrays(text)
        assert [line for block in blocks for line, _ in block["elements"]] == expected
        assert [b["joined"] for b in blocks] == ["def value():\n    x = 1\n    return x"] * 2
