"""Keep control traffic inexpensive and preserve state when hooks arrive."""
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from zipfile import ZipFile

import chimera_tp
from chimera_tp.omega_spine import OmegaSpineRuntime


def test_reads_and_overflow_do_not_import_hooks_or_office_parsers(tmp_path):
    program = r"""
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from chimera_tp.omega_spine import OmegaSpineRuntime

repo = Path(sys.argv[2])
(repo / "tiny.py").write_text("def square(x):\n    return x*x\n")
(repo / "audit.txt").write_text("\n".join("%04d:%s" % (i, "x"*94) for i in range(120)))
runtime = OmegaSpineRuntime(ops_dir=repo / "ops", ephemeral=True)
def probe(op, path, **kw):
    result = runtime.mcp.call_tool("chimera_xray_batch", dict(
        repo=str(repo), bypass_cache=True, ops=[dict(op=op, path=path, **kw)]))
    assert result["ok"], result
    return result

try:
    row = probe("file_slice", "audit.txt", start_line=1, end_line=120)
    assert row["overflow_raw_ref"]
    assert "chimera_tp.omega_spine.csharp_xray" not in sys.modules
    first = probe("outline", "tiny.py")["results"][0]
    assert first["symbols"][0]["name"] == "square"
    assert probe("outline", "tiny.py")["results"][0]["speculative_hit"]
    assert runtime._hooks is None
    assert "chimera_tp.omega_spine.hook_router" not in sys.modules
    assert "xml.etree.ElementTree" not in sys.modules and "zipfile" not in sys.modules
    raw = runtime.probe_services._mnemosyne_ref
    assert raw is not None
    router = runtime.hooks
    assert router._get_mnemosyne() is raw
    assert router.status()["speculative_hits"] == 1
    from chimera_tp.omega_spine.hook_router import SpeculativeCache
    assert type(runtime.speculative_cache) is SpeculativeCache
finally:
    runtime.close()
"""
    root = Path(chimera_tp.__file__).resolve().parents[1]
    subprocess.run([sys.executable, "-I", "-B", "-S", "-c", program, str(root), str(tmp_path)],
                   cwd=tmp_path, check=True, timeout=30)


def test_one_read_store_across_concurrent_probes_and_hook_initialization(tmp_path):
    runtime = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True)
    try:
        def access(i):
            owner = runtime.probe_services if i % 2 else runtime.hooks
            return owner._get_stigmergy(), owner._get_mnemosyne()
        with ThreadPoolExecutor(max_workers=8) as pool:
            stores = list(pool.map(access, range(32)))
        assert all(x is not None for x in stores[0])
        assert all(s is stores[0][0] and m is stores[0][1] for s, m in stores)
        assert runtime.hooks.probe_services is runtime.probe_services
        assert runtime.hooks.psychic_trailer_stats()["stigmergy_loaded"]
    finally:
        runtime.close()


def test_deferred_docx_reader_still_indexes_the_actual_paragraph(tmp_path):
    from chimera_tp.platform.mnemosyne import MnemosyneCore

    doc = tmp_path / "file.docx"
    with ZipFile(doc, "w") as stream:
        stream.writestr("word/document.xml",
                        '<w:document xmlns:w="urn:fixture"><w:body><w:p><w:r>'
                        '<w:t>one verified paragraph</w:t></w:r></w:p></w:body></w:document>')
    core = MnemosyneCore(ephemeral=True)
    try:
        indexed = core.raw.digest_document_pages(repo=tmp_path, rel_path=doc.name)
        assert indexed["ok"] and indexed["total_pages"] == 1
        result = core.raw.read_document_page(repo=tmp_path, rel_path=doc.name, page=1)
        assert result["ok"] and "one verified paragraph" in result["text"]
    finally:
        core.close()
