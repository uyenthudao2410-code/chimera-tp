"""One-shot process for the version 1 cell ABI. stdin/stdout carry bytes and limits."""

import base64
import json
import sys


def execute(req, *, input_bytes=None):
    import wasmtime as w

    config = w.Config()
    config.consume_fuel = True
    config.wasm_threads = False
    config.wasm_memory64 = False
    config.wasm_multi_memory = False
    config.parallel_compilation = False
    config.max_wasm_stack = 256 * 1024
    engine = w.Engine(config)
    module = w.Module(engine, base64.b64decode(req["module"], validate=True))
    if module.imports:
        raise ValueError("cell_imports_forbidden")
    store = w.Store(engine)
    store.set_limits(memory_size=req["memory_mib"] * 1024**2, table_elements=1024,
                     instances=1, tables=1, memories=1)
    store.set_fuel(req["fuel"])
    exports = w.Instance(store, module, []).exports(store)
    mem, run = exports.get("memory"), exports.get("run")
    if not isinstance(mem, w.Memory) or not isinstance(run, w.Func):
        raise TypeError("cell_requires_memory_and_run")
    signature = run.type(store)
    if signature.params != [w.ValType.i32()] or signature.results != [w.ValType.i32()]:
        raise ValueError("expected_run_i32_to_i32")
    data = base64.b64decode(req["input"], validate=True) if input_bytes is None else input_bytes
    if len(data) > mem.data_len(store):
        raise ValueError("input_exceeds_initial_memory")
    if data:
        mem.write(store, data, 0)
    size = run(store, len(data))
    if not 0 <= size <= min(mem.data_len(store), 1024**2):
        raise ValueError("invalid_cell_output_length")
    raw = mem.read(store, 0, size)
    used = req["fuel"] - store.get_fuel()
    if input_bytes is not None:
        return raw, used
    return {"output": base64.b64encode(raw).decode("ascii"), "fuel_used": used}


def run_framed():
    """A small JSON header and at most one MiB of raw input or output per worker."""
    source, target = sys.stdin.buffer, sys.stdout.buffer
    try:
        line = source.readline(65537)
        if len(line) > 65536 or not line.endswith(b"\n"):
            raise ValueError("invalid_frame")
        options = json.loads(line)
        data = source.read(1024**2 + 1)
        if len(data) != options["input_bytes"] or len(data) > 1024**2:
            raise ValueError("invalid_frame")
        raw, fuel = execute(options, input_bytes=data)
        header = {"output_bytes": len(raw), "fuel_used": fuel}
    except ImportError:
        header, raw = {"error": "wasmtime_unavailable"}, b""
    except Exception as exc:  # noqa: BLE001 - preserve only stable guest errors.
        header, raw = {"error": stable_error(exc)}, b""
    target.write(json.dumps(header, separators=(",", ":")).encode("ascii") + b"\n")
    target.write(raw)


def stable_error(exc):
    stable = {"cell_imports_forbidden", "cell_requires_memory_and_run", "expected_run_i32_to_i32"}
    reason = str(exc)
    return reason if reason in stable else "sandbox_rejected"


if __name__ == "__main__":
    if sys.argv[1:] == ["--framed"]:
        run_framed()
        raise SystemExit(0)
    try:
        response = execute(json.loads(sys.stdin.buffer.read(2 * 1024**2)))
    except ImportError:
        response = {"error": "wasmtime_unavailable"}
    except Exception as exc:  # noqa: BLE001 - contain native runtime errors at the child boundary.
        response = {"error": stable_error(exc)}
    print(json.dumps(response, separators=(",", ":")))
