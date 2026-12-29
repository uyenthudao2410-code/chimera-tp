"""JavaScript regex literals must not hide adjacent source from X-Ray."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from chimera_tp.omega_spine import csharp_xray as xray


class JavaScriptLiterals(TestCase):
    def test_brace_quote_and_bracket_in_regex_before_export(self):
        source = r'''function parseMessage(text) {
    const key = /^\s*\{\s*"answer"\s*:/i;
    const looksJson = /^\s*[{[]/;
    return /['"]([^'"]+)['"]/.exec(text);
}
export async function nextTask({port}) {
    await use(port);
}'''
        symbols, _, masked, _ = xray._outline_js_ts_content(source)
        self.assertEqual([(s["name"], s["start_line"], s["end_line"]) for s in symbols],
                         [("parseMessage", 1, 5), ("nextTask", 6, 8)])
        self.assertEqual(len(masked), len(source))
        self.assertIn("await use(port)", masked)
        self.assertNotIn("answer", masked)

    def test_literal_contexts_and_fake_definitions(self):
        for statement in (
            r"const ok = /\bfunction ghost\(\) \{/.test(value);",
            r"return /[\/}]/g.test(value);",
            r"if (!/[(]/u.test(value)) return;",
            r"const parts = [ /[\/)]/g, /[{}]/ ];",
            r"const obj = {rate: /x\/*y\/\//};",
            r"const value = () => /x\]{{2}/;",
            r"return /* explanation */ /[}]/.test(text);",
            r"const example = valid ? /['\x60]/ : /[(]/;",
        ):
            with self.subTest(statement=statement):
                text = "function run() {\n  " + statement + "\n  return check();\n}\nfunction kept() {}"
                mask = xray._mask_js_ts(text)
                self.assertIn("return check();", mask)
                self.assertEqual([n["name"] for n in xray._outline_js_ts_content(text)[0]], ["run", "kept"])
                self.assertNotIn("ghost", mask)

    def test_division_comments_strings_and_line_positions_survive(self):
        text = (
            "const rate = a / method(x) / b;\r\n"
            "n /= f(); const step = i++ / g() / 2;\r\n"
            "const rs = 'fake /[{}]/'; // /[(]/\r\n"
            "const ratio = end /* note */ / scale() / 2;\r\n"
            "const text = \x60keep /[{}]/ inside\x60; /* /[/ */\r\n"
            "const distance = obj.return / speed() / unit;\r\n"
        )
        masked = xray._mask_js_ts(text)
        self.assertEqual(len(text), len(masked))
        self.assertEqual([i for i, c in enumerate(text) if c == "\n"],
                         [i for i, c in enumerate(masked) if c == "\n"])
        for token in ("method(x)", "n /= f()", "i++ / g()", "scale()", "speed()"):
            self.assertIn(token, masked)
        for token in ("fake", "inside", "note"):
            self.assertNotIn(token, masked)

    def test_malformed_literal_does_not_consume_next_line(self):
        partial = "const broken = /x[\\/\nfunction stillHere() { return true; }\n"
        self.assertIn("function stillHere()", xray._mask_js_ts(partial))

    def test_nested_template_does_not_swallow_a_function(self):
        source = (
            "function paragraph(rows) {\n"
            "  return `text \\` ${rows.map(row => `inner } ${row.key} (`).join(',')} after`;\n"
            "  const note = `${({x:'}',y:/[}]/,z:`${`nested`}`}) /* } */.x}`;\n"
            "  return tag`${x => { // } ignored\n return `${x}`; }}`;\n"
            "}\nfunction lookup() { return 1; }\n"
        )
        symbols, _, masked, _ = xray._outline_js_ts_content(source)
        self.assertEqual(len(masked), len(source))
        self.assertNotIn("inner", masked)
        self.assertNotIn("ignored", masked)
        self.assertEqual([(o['name'],o['end_line']) for o in symbols],
                         [('paragraph', 6), ('lookup', 7)])

    def test_broken_classes_have_one_retry_boundary_per_line(self):
        from unittest.mock import patch

        content = "let partial = " + "/[" * 2000 + "\nconst token = /[}]/u;\n"
        with patch.object(xray, "_js_pattern_end", wraps=xray._js_pattern_end) as scan:
            masked = xray._mask_js_ts(content)
        self.assertEqual(scan.call_count, 2)
        self.assertNotIn("}", masked)
        self.assertEqual(len(masked), len(content))

    def test_bundle_reports_definition_and_real_caller_after_pattern(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "api.mjs"
            path.write_text('function token(s) { return /^[{[]/.test(s); }\n'
                            'export async function ready() { return ok(); }\n'
                            'export function invoke() { return ready(); }\n', encoding="utf8")
            result = xray.surgical_bundle(root, "ready")
            self.assertTrue(result["ok"])
            self.assertEqual(len(result["definitions"]), 1)
            self.assertTrue(any(row["symbol"] == "invoke" for row in result["callers"]))
