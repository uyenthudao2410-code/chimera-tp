"""The control plane should not pay for an unused streaming session."""
from __future__ import annotations

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

import pytest

import chimera_tp
from chimera_tp import dashboard


def test_control_only_daemon_does_not_load_conduit(tmp_path):
    child = """
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from chimera_tp import dashboard as d
root = Path(sys.argv[2])
app = d.ChimeraDaemon(config=d.OpsConfig(beam_port=0, query_port=0, dashboard_bind="127.0.0.1:0"),
                      ops_dir=root)
try:
    app.get_cached_status()
    app.platform.capabilities()
    app.platform.pulse_summary()
finally:
    app.close()
assert not (root / 'timemachine').exists()
for name in ('ct_scanner', 'precog_conduit'):
    assert 'chimera_tp.platform.' + name not in sys.modules, name
"""
    root = Path(chimera_tp.__file__).resolve().parents[1]
    subprocess.run([sys.executable, "-I", "-S", "-B", "-c", child, str(root), str(tmp_path)],
                   cwd=tmp_path, timeout=20, check=True)


def test_first_conduit_requests_are_serialized_per_daemon(tmp_path):
    app = dashboard.ChimeraDaemon(
        config=dashboard.OpsConfig(beam_port=0, query_port=0, dashboard_bind="127.0.0.1:0"),
        ops_dir=tmp_path,
    )
    host = app.platform

    def request(_):
        for route in ("/v1/dna/list", "/v1/openai/precog/stats", "/v1/openai/turns"):
            status, data = host.handle_get(urlparse(route), {}, client_ip="127.0.0.1")
            assert status == 200 and data["ok"]
        return host._dna, host._precog_pool, host._turn_tm

    try:
        with ThreadPoolExecutor(max_workers=8) as workers:
            results = list(workers.map(request, range(16)))
        assert all(row == results[0] for row in results)
        dna, pool, history = results[0]
        assert dna.path == tmp_path / "model_dna.json"
        assert history.state_dir == tmp_path / "timemachine"
        assert pool._thread is None
        status, result = host.handle_post(urlparse("/v1/dna/classify"), b'{"text":"ok"}', {},
                                          client_ip="127.0.0.1")
        assert status == 200 and result
    finally:
        app.close()
    assert pool._stop.is_set()
    for name in ("_dna", "_precog_pool", "_turn_tm"):
        with pytest.raises(RuntimeError, match="substrate_closed"):
            getattr(host, name)
