"""Two isolated HTTP nodes and two dummy origins. Never use a configured resolver.

Select a checkout with --root. Report the actual POST path on both a shared
model and a remote-only model. Exit nonzero on repeat visits even if a later
fallback returned 200. The fixture limits traversal independently of the SUT.
"""
from __future__ import annotations

import argparse
import copy
import http.client
import http.server
import json
import sys
import tempfile
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

HOST = "127.0.0.1"
LIMIT = 6
MODELS = "/v1/openai/v1/models"
CHAT = "/v1/openai/v1/chat/completions"


def origin(stack, name, log):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, doc):
            raw = json.dumps(doc).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            assert self.path == "/v1/models"
            self.reply({"data": [{"id": "common"}, {"id": name + "-only"}]})

        def do_POST(self):
            assert self.path == "/v1/chat/completions"
            doc = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            log.append([name, doc["model"]])
            self.reply({"id": "fixture", "origin": name, "model": doc["model"], "choices": []})

    server = stack.enter_context(http.server.HTTPServer((HOST, 0), Handler))
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    stack.callback(thread.join, 2)
    stack.callback(server.shutdown)
    return f"http://{HOST}:{server.server_port}"


def send(node, model=None, headers=None):
    conn = http.client.HTTPConnection(*node.http_addr, timeout=6.0)
    try:
        if model:
            raw = json.dumps({"model": model, "messages": [{"role": "user", "content": "fixture"}]})
            conn.request("POST", CHAT, raw, {"Content-Type": "application/json", **(headers or {})})
        else:
            conn.request("GET", MODELS, headers=headers or {})
        with conn.getresponse() as response:
            result = json.loads(response.read())
            assert response.status == 200, response.status
            return result
    finally:
        conn.close()


def run():
    from chimera_tp.autopilot import OpsConfig
    from chimera_tp.dashboard import ChimeraDaemon

    with ExitStack() as stack:
        visits, delivered = [], []
        lock = threading.Lock()
        names = ("a", "b")
        local = {n: origin(stack, n, delivered) for n in names}
        nodes = {}
        peers = {}
        budget = {"remaining": LIMIT}
        linked = False

        def bind(name, remote):
            host = nodes[name].platform
            choose = type(host)._discover_openai_gateways

            def counted(headers, *, model=""):
                with lock:
                    hop = any(k.lower() == "x-chimera-openai-hop" for k in headers)
                    visits.append([name, bool(hop), bool(model)])
                    budget["remaining"] -= 1
                    # A local-only terminal at the fixture boundary prevents
                    # old software from creating an unbounded HTTP chain.
                    if budget["remaining"] <= 0:
                        return [(local[name], {})]
                view = copy.copy(host)
                view.ephemeral = False
                view.registry = SimpleNamespace(list_apps=lambda: [])
                view.daemon = SimpleNamespace(
                    config=SimpleNamespace(tquota_relay_url=local[name], peer_ipv4=HOST if linked else ""),
                    active_edge_peer_base=lambda: peers[remote],
                    http_addr=nodes[name].http_addr,
                )
                routes = choose(view, headers, model=model)
                allowed = {local[name], peers[remote] + "/v1/openai"}
                assert all(url in allowed and urlsplit(url).hostname == HOST for url, _ in routes)
                return routes

            host._discover_openai_gateways = counted

        for n in names:
            folder = stack.enter_context(tempfile.TemporaryDirectory())
            config = OpsConfig(
                node_name="fixture-" + n, role="controller", dashboard_bind=HOST + ":0",
                beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0, warp_port=-1,
                edge_proxy_port=-1, allowed_query_roots=[folder], search_roots=[folder],
                edge_targets={}, phantom_enabled=False, tquota_relay_url=local[n],
            )
            node = ChimeraDaemon(config=config, ops_dir=Path(folder) / "ops", auto_seed_on_empty=False).start()
            stack.callback(node.close)
            nodes[n] = node
            peers[n] = f"http://{HOST}:{node.http_addr[1]}"
        bind("a", "b")
        bind("b", "a")

        def reset():
            with lock:
                visits.clear()
                delivered.clear()
                budget["remaining"] = LIMIT

        for n in names:
            reset()
            send(nodes[n])
        linked = True
        for n in names:
            reset()
            nodes[n].platform._openai_models_ts = time.monotonic() - 301
            send(nodes[n])
        result = {}
        for model, target in (("common", "a"), ("b-only", "b")):
            reset()
            response = send(nodes["a"], model)
            expected = [["a", False, True]]
            if target == "b":
                expected.append(["b", True, True])
            result[model] = dict(
                visits=list(visits), delivered=list(delivered), origin=response.get("origin"),
                ok=visits == expected and delivered == [[target, model]] and response.get("origin") == target,
            )
        reset()
        for n in names:
            nodes[n].platform._openai_models_ts = time.monotonic() - 301
        result_ids = sorted(item["id"] for item in send(nodes["a"])["data"] if item["id"].endswith("-only"))
        result["cold"] = dict(
            visits=list(visits), ids=result_ids,
            ok=visits == [["a", False, False], ["b", True, False]] and result_ids == ["a-only", "b-only"],
        )
        reset()
        remote_ids = sorted(item["id"] for item in send(
            nodes["a"], headers={"x-chimera-OPENAI-hop": "1"}
        )["data"] if item["id"].endswith("-only"))
        result["returned"] = dict(ids=remote_ids, visits=list(visits),
                                  ok=remote_ids == ["a-only"] and len(visits) <= 1)
        return {"ok": all(v["ok"] for v in result.values()), "bound": LIMIT, "cases": result}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(args.root.resolve()))
    data = run()
    encoded = json.dumps(data, separators=(",", ":"), allow_nan=False)
    if args.out:
        with args.out.open("x", encoding="utf-8") as output:
            output.write(encoded + "\n")
    print(encoded)
    return 0 if data["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
