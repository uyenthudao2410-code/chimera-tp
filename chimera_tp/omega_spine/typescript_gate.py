"""Optional, pinned TypeScript compiler. Run in a caged Node child only."""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

VERSION = "5.9.3"
SHA256 = "3ae902c92cc44dace175c0e69e13a4b0899f6983c6121d76b9ab8dd5795e7675"
DECLARATIONS = "732ccf21d3c6b0d374eb52fc133d67689c6d75ffb2fa6e60358269184112af23"
TOOLCHAIN = Path.home() / ".chimera" / "toolchains" / ("typescript-" + VERSION)

# Verify the same bytes that are compiled. The gate never links, evaluates
# or emits project sources. A JS/TS test run is a separate, fresh invocation.
_COMPILER = r"""
const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');
const {createRequire} = require('node:module');
const vm = require('node:vm');
const [compiler, expected, declarations, mode, ...files] = process.argv.slice(1);
const sha = bytes => createHash('sha256').update(bytes).digest('hex');

function load() {
    if (fs.statSync(compiler).size > 12 * 1024 * 1024) throw Error('compiler size');
    const bytes = fs.readFileSync(compiler);
    if (createHash('sha256').update(bytes).digest('hex') !== expected) {
        throw Error('compiler digest');
    }
    const mod = {exports: {}};
    const run = vm.compileFunction(bytes.toString('utf8'),
        ['exports', 'require', 'module', '__filename', '__dirname'], {filename: compiler});
    run(mod.exports, createRequire(compiler), mod, compiler, path.dirname(compiler));
    return mod.exports;
}

let ts;
try {
    ts = load();
} catch (e) {
    console.error('Verified TypeScript compiler unavailable:', e.message);
    process.exit(78);
}

function report(errors, code = 1) {
    if (!errors.length) return;
    const host = {
        getCanonicalFileName: f => f,
        getCurrentDirectory: () => process.cwd(),
        getNewLine: () => '\n'
    };
    console.error(ts.formatDiagnostics(errors.slice(0, 8), host).slice(-2000));
    process.exit(code);
}

function incomplete(reason) {
    console.error(reason);
    process.exit(79);
}

function bindDeclarations() {
    const root = path.dirname(compiler);
    const pinned = new Map();
    const canonical = file => ts.sys.useCaseSensitiveFileNames ? path.resolve(file)
        : path.resolve(file).toLowerCase();
    const names = fs.readdirSync(root).filter(n => /^lib[.a-z0-9-]*\.d\.ts$/.test(n)).sort();
    if (names.length !== 100) incomplete('Incomplete TypeScript declarations');
    const rows = names.map(name => {
        const file = path.join(root, name);
        const stat = fs.lstatSync(file);
        if (!stat.isFile() || stat.size > 2 * 1024 * 1024) incomplete('Invalid declaration');
        const data = fs.readFileSync(file);
        pinned.set(canonical(file), data.toString('utf8').replace(/^\uFEFF/, ''));
        return [name, sha(data)];
    });
    if (sha(JSON.stringify(rows)) !== declarations) incomplete('Declaration digest mismatch');
    // Supply the very same bytes to the compiler, even if the package on
    // disk changes between program creation and lazy reference resolution.
    const read = ts.sys.readFile.bind(ts.sys);
    ts.sys.readFile = (name, encoding) => pinned.get(canonical(name)) ?? read(name, encoding);
}

const names = files.map(file => path.resolve(file));
const syntax = ts.createProgram(names, {
    noEmit: true, noResolve: true, noLib: true, types: [],
    allowJs: true, jsx: ts.JsxEmit.Preserve, target: ts.ScriptTarget.ESNext
});
for (const name of names) {
    const file = syntax.getSourceFile(name);
    if (!file) {
        console.error('Source file missing:', name);
        process.exit(78);
    }
    report(syntax.getSyntacticDiagnostics(file));
}
if (mode === 'types') {
    try {
        bindDeclarations();
    } catch (e) {
        incomplete(e.message);
    }
    const config = path.resolve('tsconfig.json');
    const input = ts.readConfigFile(config, ts.sys.readFile);
    if (input.error) report([input.error], 2);
    const parsed = ts.parseJsonConfigFileContent(input.config, ts.sys, process.cwd(),
                                                 {noEmit: true}, config);
    report(parsed.errors, 2);
    if (parsed.options.noCheck) incomplete('tsconfig disables type checking');
    const program = ts.createProgram({
        rootNames: parsed.fileNames,
        options: parsed.options,
        projectReferences: parsed.projectReferences
    });
    for (const name of names) {
        const file = program.getSourceFile(name);
        if (!file) incomplete('Changed source excluded by tsconfig: ' + name);
        const directive = file.checkJsDirective;
        if (directive && !directive.enabled) incomplete('Source disables type checking: ' + name);
        if (file.isDeclarationFile && parsed.options.skipLibCheck) {
            incomplete('Declaration checking disabled: ' + name);
        }
        if (/\.[cm]?jsx?$/i.test(name) && !directive && !parsed.options.checkJs) {
            incomplete('JS type checking disabled: ' + name);
        }
    }
    report(ts.getPreEmitDiagnostics(program), 2);
}
console.log('Chimera TypeScript', ts.version, mode, names.length, sha(files.join('\0')));
"""


def completed(argv, stdout):
    """Require the compiler to finish the requested operation on this batch."""
    index = argv.index("--")
    mode = argv[index + 4]
    files = argv[index + 5:]
    scope = hashlib.sha256("\0".join(files).encode("utf8")).hexdigest()
    return str(stdout).splitlines() == [f"Chimera TypeScript {VERSION} {mode} {len(files)} {scope}"]


def _single_thread(platform, quota):
    return platform.startswith("linux") and quota is not None and 0 < quota <= 100


def commands(exe, repo, sources, *, check_types):
    """Keep argv bounded on Windows. A type check covers one unsplit program."""
    compiler = TOOLCHAIN / "lib" / "typescript.js"
    if not compiler.is_file():
        compiler = repo / "node_modules" / "typescript" / "lib" / "typescript.js"
    if not compiler.is_file() or (check_types and not (repo / "tsconfig.json").is_file()):
        raise ValueError("verified TypeScript 5.9.3 and a tsconfig.json for type checking are required")
    prefix = [exe, "--max-old-space-size=" + ("384" if os.name == "nt" else "176"),
              "--input-type=commonjs", "--eval", _COMPILER, "--", str(compiler), SHA256, DECLARATIONS,
              "types" if check_types else "syntax"]
    if sys.platform.startswith("linux") and os.environ.get("CHIMERA_TYPESCRIPT_SINGLE_THREAD") != "0":
        from chimera_tp.platform.peer_guard import verified_cpu_quota_pct

        # Multiple V8 background tasks compete for a single CPU in the guest.
        # This flag belongs to our compiler only, never to the project's tests.
        if _single_thread(sys.platform, verified_cpu_quota_pct()):
            prefix.insert(1, "--single-threaded")
    batch, units = [], 0
    for source in sources:
        cost = len(source.encode("utf-16-le")) // 2 + 6
        if cost > 21000 or (check_types and units + cost > 21000):
            raise ValueError("TypeScript command exceeds the verification budget")
        if units + cost > 21000:
            yield [*prefix, *batch]
            batch, units = [], 0
        batch.append("./" + source)
        units += cost
    if batch or check_types:
        yield [*prefix, *batch]
