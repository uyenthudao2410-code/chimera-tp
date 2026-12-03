"""Run only the five GENESIS primitives on a dedicated HTTP socket."""

from __future__ import annotations

import os
import sys

from .capability import CapabilityProbe


def make_server(root, name, bind=("127.0.0.1", 0), mode=None, *, background_init=False, probe=None):
    import json
    import socket
    from pathlib import Path
    from socketserver import BaseRequestHandler, ThreadingTCPServer
    from threading import Lock, Thread

    from ..mycelium_mesh import MyceliumMeshEngine
    from . import Rejected
    from .http import admit, loopback
    from .wire import blob_response, receive, response
    from .workers import Task

    mesh = MyceliumMeshEngine(chimera_dir=Path(root), node_name=name)
    local = loopback(bind[0])
    if not local and (mode or mesh.mode) != "federated":
        raise Rejected("island_and_spore_only_require_loopback_bind")
    state_dir = mesh.chimera_dir / "genesis"
    probe = probe or CapabilityProbe(state_dir)
    mirage = None
    mirage_lock = Lock()
    upload_slot = Lock()
    def store():
        nonlocal mirage
        with mirage_lock:
            if mirage is None:
                from ..hyperion_mesh import HyperionEvolutionEngine
                mirage = HyperionEvolutionEngine(mesh=mesh, chimera_dir=mesh.chimera_dir)
        return mirage

    class Handler(BaseRequestHandler):
        def handle(self):
            reserved = False

            def gate(method, path, headers):
                nonlocal reserved
                if method not in ("GET", "POST"):
                    raise Rejected("unsupported_method", 400)
                admit(method, path, headers, self.client_address[0], mesh.mode)
                if method == "POST" and path == "/v1/genesis/cas/put" and int(headers["Content-Length"]) >= 65536:
                    reserved = upload_slot.acquire(blocking=False)
                    if not reserved:
                        raise Rejected("large_upload_busy", 429)

            try:
                msg = receive(self.request, request=True, admit_headers=gate, spool_upload=True)
                if msg.upload is not None:
                    from .uploads import receive_upload
                    with msg.upload:
                        obj = receive_upload(self.server.genesis.cells, msg.upload)
                    response(self.request, 200, obj)
                    return
                body = json.loads(msg.data) if msg.method == "POST" else {}
                msg.data.clear()
                if not isinstance(body, dict):
                    raise Rejected("expected_json_object")
                if msg.method == "POST" and msg.path == "/v1/genesis/cas/get":
                    raw = self.server.genesis.cells.read(body.get("project", "personal"), body.get("digest"))
                    blob_response(self.request, raw)
                    return
                if msg.method == "GET" and msg.path == "/v1/genesis/capability":
                    # The operator can inspect local hardware while identity storage is opening.
                    ready = self.server.ready.done()
                    device = self.server.genesis.probe if ready else probe
                    obj = {"tensor": device.sample(), "node": mesh.node_name, "identity_ready": ready}
                elif msg.method == "GET" and msg.path == "/.well-known/chimera.json":
                    local = self.server.genesis.rows()[0]
                    obj = {"protocol": 29, "identity": local["id"], "node": local["name"],
                           "tensor": local["tensor"], "intent": "/v1/intent/submit"}
                else:
                    obj = self.server.genesis.dispatch(msg.method, msg.path, body)
                status = 422 if obj.get("ok") is False else 200
            except Rejected as exc:
                status, obj = exc.status, {"ok": False, "error": str(exc)}
            except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
                status, obj = 400, {"ok": False, "error": "invalid_genesis_message"}
            except (ImportError, OSError):
                status, obj = 503, {"ok": False, "error": "genesis_dependency_unavailable"}
            finally:
                if reserved:
                    upload_slot.release()
            try:
                response(self.request, status, obj)
            except (OSError, TimeoutError):
                pass

    class Server(ThreadingTCPServer):
        allow_reuse_address = True
        address_family = socket.AF_INET6 if ":" in bind[0] else socket.AF_INET

        @property
        def genesis(self):
            return self.ready.result()

        @property
        def server_port(self):
            return self.server_address[1]

        daemon_threads = False

        def get_request(self):
            conn, addr = super().get_request()
            conn.settimeout(18)
            return conn, addr

        def server_close(self):
            super().server_close()
            if hasattr(self, "ready"):
                self.ready.ready.wait()
                if self.ready.error is None:
                    self.genesis.close()

    server = Server(bind, Handler)

    def initialize():
        from .service import Genesis
        if mode and mode != mesh.mode:
            mesh.set_mode(mode, reason="genesis_kernel_start")
        return Genesis(state_dir, mesh, store, probe=probe,
                       discovery_port=None if local else lambda: server.server_port)

    server.ready = Task(initialize, ())
    if background_init:
        Thread(target=server.ready.run, name="genesis-identity", daemon=True).start()
    else:
        server.ready.run()
        if server.ready.error is not None:
            server.server_close()
            raise server.ready.error
    return server


def main(argv=None):
    from chimera_genesis import main as console_main
    return console_main(argv)


def serve(args, boot):
    import json
    import socket
    from threading import Thread

    probe = CapabilityProbe(os.path.join(args.home, "genesis"), initial=boot)
    if boot is None:
        tensor = probe.sample()
        if args.ready_events:
            print(json.dumps({"event": "capability", "tensor": tensor}), flush=True)
    node = args.node or socket.gethostname()
    with make_server(args.home, node, (args.bind, args.port), args.mode, background_init=True, probe=probe) as server:
        address = {"listen": server.server_address, "pid": os.getpid()}
        if args.ready_events:
            print(json.dumps({**address, "event": "listening"}), flush=True)
        serving = Thread(target=server.serve_forever, name="genesis-http", daemon=True)
        serving.start()
        try:
            service = server.genesis
            print(json.dumps({**address, "id": service.auth.id, "mode": service.mode}), flush=True)
            while serving.is_alive():
                serving.join(1)
        except KeyboardInterrupt:
            pass
        finally:
            server.shutdown()
            serving.join()
    return 0


if __name__ == "__main__":
    sys.exit(main())
