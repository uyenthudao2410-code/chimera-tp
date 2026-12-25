"""Cross-file contracts and bounded Python AST analysis.

Small checks run in the caller. Large syntax checks share an isolated,
idle-expiring compiler. Cross-file checks always use a fresh interpreter
when the total dependency budget exceeds the inline limit.
Catches the 4 most common multi-turn LLM coding failures statically before pytest ever runs:
  1. `MISSING_SUBMODULE_IMPORT`: e.g. calling `urllib.parse.quote` when only `import urllib.request` exists.
  2. `INVALID_KWARG`: passing an unknown keyword argument to a local repo function/dataclass/class
     that does not accept `**kwargs` (e.g. `OpsConfig(http_port=0)`).
  3. `MISSING_METHOD`: calling a nonexistent method on a locally constructed repo class that has
     no `__getattr__` (e.g. `daemon.stop()` when `ChimeraDaemon` defines `.close()`).
  4. `SUSPECT_DICT_KEY` (advisory): indexing/getting a literal key absent from a callee's statically
     known returned dict keys (e.g. `item.get("rel_path")` when callee returns `{"path": ...}`).
"""

from __future__ import annotations

import ast
import difflib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any


_SPLIT_STDLIB_SUBMODULES: dict[str, frozenset[str]] = {
    "urllib": frozenset({"parse", "request", "error", "response", "robotparser"}),
    "http": frozenset({"client", "server", "cookies", "cookiejar"}),
    "concurrent": frozenset({"futures"}),
    "importlib": frozenset({"util", "machinery", "metadata", "resources", "abc"}),
    "unittest": frozenset({"mock"}),
    "xml": frozenset({"etree", "dom", "sax", "parsers"}),
    "email": frozenset({"message", "mime", "parser", "policy", "utils", "header"}),
    "collections": frozenset({"abc"}),
    "logging": frozenset({"handlers", "config"}),
    "asyncio": frozenset({"subprocess", "streams", "queues", "locks"}),
    "multiprocessing": frozenset({"pool", "queues", "shared_memory", "connection"}),
}

_METHOD_SYNONYMS: dict[str, tuple[str, ...]] = {
    "stop": ("close", "shutdown", "terminate", "cancel", "halt"),
    "close": ("stop", "shutdown", "dispose", "release"),
    "start": ("run", "open", "begin", "launch"),
    "delete": ("remove", "unlink", "pop", "drop", "clear"),
    "remove": ("delete", "pop", "discard", "clear"),
    "get": ("fetch", "read", "load", "lookup"),
    "save": ("write", "dump", "store", "persist", "put"),
}


def _suggest_name(bad: str, candidates: set[str] | list[str], *, limit: int = 3) -> list[str]:
    cand_list = sorted({str(c) for c in candidates if c and not str(c).startswith("__")})
    if not cand_list:
        return []
    out: list[str] = []
    for syn in _METHOD_SYNONYMS.get(bad.lower(), ()):
        if syn in cand_list and syn not in out:
            out.append(syn)
    for m in difflib.get_close_matches(bad, cand_list, n=limit, cutoff=0.52):
        if m not in out:
            out.append(m)
    return out[:limit]


def _resolve_module_file(repo: Path, caller_rel: str, module: str | None, level: int) -> Path | None:
    """Resolve a Python import target strictly inside `repo`."""
    try:
        if level > 0:
            base = (repo / caller_rel).parent
            for _ in range(level - 1):
                base = base.parent
            parts = [p for p in (module or "").split(".") if p]
            cand = base.joinpath(*parts)
        else:
            if not module:
                return None
            parts = [p for p in module.split(".") if p]
            cand = repo.joinpath(*parts)
        for fp in (cand.with_suffix(".py"), cand / "__init__.py"):
            if fp.is_file():
                fp.resolve().relative_to(repo.resolve())
                return fp
    except Exception:
        return None
    return None


# Count the whole parse, including indirect imports. Python ASTs can cost
# over 100 bytes per source byte. Limit concurrent large checks to one.
_INLINE_LIMIT = 24 * 1024
_WORKER_SLOT = threading.BoundedSemaphore(1)


class _NeedsWorker(Exception):
    pass


class _ParseBudget(dict):
    def __init__(self, isolated: bool):
        super().__init__()
        self.remaining = None if isolated else _INLINE_LIMIT

    def charge(self, size: int) -> None:
        if self.remaining is not None:
            self.remaining -= size
            if self.remaining < 0:
                raise _NeedsWorker


def _failure(path: str, message: str, code: str = "PY_WORKER", line: int = 1, col: int = 0):
    diagnostic = dict(file=path, line=line, col=col, severity="error", code=code, message=message)
    return dict(ok=False, lang="python", diagnostics=[diagnostic], errors=[diagnostic],
                warnings=[], error_count=1, warning_count=0)


def _isolated(request: dict[str, Any]) -> dict[str, Any]:
    """Only exchange source and diagnostics. Never import the target project."""
    started = time.perf_counter()
    try:
        with _WORKER_SLOT:
            # Large edits often go straight from syntax to contract analysis.
            # A compiler idling during this peak otherwise costs another heap.
            from ..platform.syntax_worker import release_compiler
            release_compiler()
            proc = subprocess.run(
                [sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve())],
                input=json.dumps(request, ensure_ascii=False).encode("utf-8"),
                capture_output=True, timeout=45, check=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        result = json.loads(proc.stdout)
        if not isinstance(result, dict) or "ok" not in result:
            raise ValueError("invalid worker response")
    except (OSError, subprocess.SubprocessError, ValueError, UnicodeError) as exc:
        path = request.get("path") or next(iter(request.get("files", {})), "<memory>")
        result = _failure(path, f"Python analysis failed ({type(exc).__name__})")
    result["isolated"] = True
    result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
    return result


def python_syntax(content: str, path: str, *, isolated: bool = False) -> dict[str, Any]:
    from ..platform.syntax_worker import check_source, large_syntax
    if isolated or len(content) <= _INLINE_LIMIT:
        return check_source(content, path)
    try:
        with _WORKER_SLOT:
            return large_syntax(content, str(path))
    except (OSError, subprocess.SubprocessError, ValueError, UnicodeError) as exc:
        return _failure(path, f"Python syntax worker failed ({type(exc).__name__})")


def _parse_python(text: str, name: str) -> ast.Module:
    # Match the compile gate and verify the encoding declaration when the file starts with a BOM.
    source = text.encode("utf-8") if text.startswith("\ufeff") else text
    return ast.parse(source, filename=name)


def _parse_module_source(
    fp: Path,
    staged_text_by_abs: dict[Path, str],
    ast_cache: _ParseBudget,
) -> ast.Module | None:
    res = fp.resolve()
    if res in ast_cache:
        return ast_cache[res]
    try:
        src = staged_text_by_abs.get(res)
        if src is None:
            if not res.is_file() or res.stat().st_size > 1_024 * 1024:
                ast_cache[res] = None
                return None
            src = res.read_text(encoding="utf-8", errors="replace")
        ast_cache.charge(len(src))
        tree = _parse_python(src, str(res))
    except _NeedsWorker:
        raise
    except (OSError, SyntaxError, RecursionError, ValueError):
        tree = None
    ast_cache[res] = tree
    return tree


def _expression_nodes(statement):
    """Visit each expression once. Nested statement bodies have their own bindings."""
    stack = [statement]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(child for child in ast.iter_child_nodes(node) if not isinstance(child, ast.stmt))


def _function_nodes(function):
    stack = list(function.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def _return_values(function):
    """A return can only occur in a statement suite owned by this function."""
    pending = list(function.body)
    values = []
    while pending:
        stmt = pending.pop()
        if isinstance(stmt, ast.Return):
            if stmt.value is not None:
                values.append(stmt.value)
        elif not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for field in ("body", "orelse", "finalbody", "handlers", "cases"):
                pending.extend(getattr(stmt, field, ()))
    return values


def _extract_return_dict_keys(fn_node: ast.FunctionDef | ast.AsyncFunctionDef, values=None) -> set[str] | None:
    """If all concrete returns are literal dicts or lists of literal dicts, return their static key union."""
    keys: set[str] = set()
    found_dict = False

    def _collect_dict(d_node: ast.Dict) -> bool:
        nonlocal found_dict
        if any(k is None for k in d_node.keys):  # **unpacking -> dynamic keys
            return False
        local_keys: set[str] = set()
        for k in d_node.keys:
            if isinstance(k, ast.Constant) and isinstance(k.value, str):
                local_keys.add(k.value)
            else:
                return False
        if local_keys:
            keys.update(local_keys)
            found_dict = True
        return True

    # Collect local list-append literal dict patterns (e.g. `scored.append({"path": ..., "strength": ...})`)
    list_item_keys: dict[str, set[str]] = {}
    list_dynamic: set[str] = set()
    returns = _return_values(fn_node) if values is None else values
    candidates = set()
    for value in returns:
        if isinstance(value, ast.Dict) or (isinstance(value, ast.Constant) and value.value is None):
            continue
        source = value.value if isinstance(value, ast.Subscript) else value
        if not isinstance(source, ast.Name) or source.id == "self":
            return None
        candidates.add(source.id)
    # Only a returned list variable needs a scan for append expressions.
    for node in (_function_nodes(fn_node) if candidates else ()):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "append"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in candidates
            and len(node.args) == 1
        ):
            lname = node.func.value.id
            arg0 = node.args[0]
            if isinstance(arg0, ast.Dict) and all(isinstance(k, ast.Constant) and isinstance(k.value, str) for k in arg0.keys):
                list_item_keys.setdefault(lname, set()).update(k.value for k in arg0.keys if isinstance(k, ast.Constant))
            else:
                list_dynamic.add(lname)

    for val in returns:
        if isinstance(val, ast.Dict):
            if not _collect_dict(val):
                return None
        elif isinstance(val, ast.Constant) and val.value is None:
            continue
        else:
            source = val.value if isinstance(val, ast.Subscript) else val
            if not isinstance(source, ast.Name) or source.id not in list_item_keys or source.id in list_dynamic:
                return None  # a dynamic return prevents an exhaustive key set
            keys.update(list_item_keys[source.id])
            found_dict = True
    return keys if (found_dict and keys) else None


def _extract_callable_contract(tree: ast.Module, name: str) -> dict[str, Any] | None:
    """Extract parameter names, methods, dynamic-attr flags, and static return keys for a top-level symbol."""
    class_map: dict[str, ast.ClassDef] = {
        n.name: n for n in tree.body if isinstance(n, ast.ClassDef)
    }
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            args = node.args
            has_kw = args.kwarg is not None
            param_names = {a.arg for a in (args.posonlyargs + args.args + args.kwonlyargs)}
            return {
                "kind": "function",
                "name": name,
                "has_kwargs": has_kw,
                "params": param_names,
                "return_keys": _extract_return_dict_keys(node),
            }
        if isinstance(node, ast.ClassDef) and node.name == name:
            methods: set[str] = set()
            method_contracts: dict[str, dict[str, Any]] = {}
            has_dynamic_attr = False
            has_init = False
            init_has_kwargs = False
            init_params: set[str] = set()
            is_dataclass = any(
                (isinstance(d, ast.Name) and d.id == "dataclass")
                or (isinstance(d, ast.Attribute) and d.attr == "dataclass")
                or (
                    isinstance(d, ast.Call)
                    and (
                        (isinstance(d.func, ast.Name) and d.func.id == "dataclass")
                        or (isinstance(d.func, ast.Attribute) and d.func.attr == "dataclass")
                    )
                )
                for d in node.decorator_list
            )
            dc_fields: set[str] = set()

            # Walk class + same-file base classes
            chain: list[ast.ClassDef] = [node]
            has_external_base = False
            for base in node.bases:
                if isinstance(base, ast.Name) and base.id in class_map:
                    chain.append(class_map[base.id])
                elif not (isinstance(base, ast.Name) and base.id == "object"):
                    has_external_base = True

            for cls_n in chain:
                for stmt in cls_n.body:
                    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        methods.add(stmt.name)
                        if stmt.name in ("__getattr__", "__getattribute__"):
                            has_dynamic_attr = True
                        if stmt.name == "__init__" and not has_init:
                            has_init = True
                            init_has_kwargs = stmt.args.kwarg is not None
                            init_params = {
                                a.arg
                                for a in (stmt.args.posonlyargs + stmt.args.args + stmt.args.kwonlyargs)
                                if a.arg != "self"
                            }
                        m_params = {
                            a.arg
                            for a in (stmt.args.posonlyargs + stmt.args.args + stmt.args.kwonlyargs)
                            if a.arg not in ("self", "cls")
                        }
                        if stmt.name in method_contracts and cls_n is not node:
                            continue  # A base method must not replace a derived override.
                        values = _return_values(stmt)
                        method_contracts[stmt.name] = {
                            "has_kwargs": stmt.args.kwarg is not None,
                            "params": m_params,
                            "return_keys": _extract_return_dict_keys(stmt, values),
                            "returns_self": _method_returns_self(stmt, name, values),
                        }
                    elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                        dc_fields.add(stmt.target.id)
                        methods.add(stmt.target.id)
                    elif isinstance(stmt, ast.Assign):
                        for tgt in stmt.targets:
                            if isinstance(tgt, ast.Name):
                                methods.add(tgt.id)

            # Also collect self.<attr> = ... from __init__ so attributes aren't flagged as missing methods
            for cls_n in chain:
                for stmt in cls_n.body:
                    if isinstance(stmt, ast.FunctionDef) and stmt.name == "__init__":
                        for sub in ast.walk(stmt):
                            if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name) and sub.value.id == "self":
                                if isinstance(sub.ctx, ast.Store):
                                    methods.add(sub.attr)

            if is_dataclass and not has_init:
                params = dc_fields
                has_kw = has_external_base
            elif has_init:
                params = init_params
                has_kw = init_has_kwargs
            else:
                params = set()
                has_kw = True  # Unknown inherited __init__

            return {
                "kind": "class",
                "name": name,
                "has_kwargs": has_kw,
                "params": params,
                "methods": methods,
                "method_contracts": method_contracts,
                "has_dynamic_attr": has_dynamic_attr or has_external_base,
            }
    return None


def _method_returns_self(fn: ast.FunctionDef | ast.AsyncFunctionDef, cls_name: str, values=None) -> bool:
    returns = _return_values(fn) if values is None else values
    if any(isinstance(value, ast.Name) and value.id == "self" for value in returns):
        return True
    if fn.returns is not None:
        ret_str = ast.unparse(fn.returns) if hasattr(ast, "unparse") else ""
        if cls_name in ret_str or "Self" in ret_str:
            return True
    return False


def nano_mode() -> str:
    """Advisories never affect the cross-file contract verdict by default."""
    mode = os.environ.get("CHIMERA_NANO_GATE", "advisory").strip().lower()
    return mode if mode in {"strict", "advisory"} else "off"


def nano_diagnostics(tree: ast.Module, rel: str) -> list[dict[str, Any]]:
    """Review private, module-level, direct-call-only indirection.

    A single reference is insufficient evidence if it escapes (e.g. a callback),
    is a recursive call, or the definition has lifecycle hooks.
    """
    candidates = {}
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.ClassDef)) or node.decorator_list:
            continue
        if not node.name.startswith("_") or node.name.startswith("__"):
            continue
        if isinstance(node, ast.ClassDef):
            if node.bases or node.keywords or not node.name.endswith(
                ("Base", "Factory", "Manager", "Adapter", "DTO")
            ):
                continue
            kind = "NANO_ABSTRACTION"
        else:
            if len(node.body) != 1 or not isinstance(node.body[0], ast.Return):
                continue
            expr = node.body[0].value
            if not isinstance(expr, ast.Call) or not isinstance(expr.func, ast.Name):
                continue
            args = node.args
            if (args.defaults or args.kwonlyargs or args.kwarg or args.vararg or expr.keywords
                    or any(not isinstance(a, ast.Name) for a in expr.args)
                    or [a.id for a in expr.args] != [a.arg for a in (*args.posonlyargs, *args.args)]):
                continue
            kind = "NANO_FORWARDER"
        candidates[node.name] = (node, kind)
    if not candidates:
        return []

    calls: dict[str, list[ast.Call]] = {}
    uses: dict[str, int] = {}
    for part in ast.walk(tree):
        if isinstance(part, ast.Call) and isinstance(part.func, ast.Name) and part.func.id in candidates:
            calls.setdefault(part.func.id, []).append(part)
        elif isinstance(part, ast.Name) and part.id in candidates:
            uses[part.id] = uses.get(part.id, 0) + 1
        elif isinstance(part, ast.Constant) and isinstance(part.value, str):
            candidates.pop(part.value, None)  # __all__, getattr or registry
    result = []
    for name, (node, code) in candidates.items():
        refs = calls.get(name, [])
        if len(refs) != 1 or uses.get(name) != 1:
            continue
        if node.lineno <= refs[0].lineno <= (node.end_lineno or node.lineno):
            continue
        result.append({
            "file": rel, "line": node.lineno, "col": node.col_offset,
            "severity": "warning", "code": code, "symbol": name,
            "message": f"{name} has one direct call at L{refs[0].lineno}. "
                       "Consider inline logic or an existing primitive if the boundary is unnecessary.",
        })
    return result


def _previous_nano_symbols(repo: Path, file: Path, rel: str) -> set[tuple[str, str]] | None:
    if not file.is_relative_to(repo):
        return None
    try:
        with file.open("rb") as stream:
            raw = stream.read(96_001)
        if len(raw) <= 96_000:
            return {(d["code"], d["symbol"]) for d in nano_diagnostics(ast.parse(raw), rel)}
    except FileNotFoundError:
        return set()
    except (SyntaxError, OSError, ValueError, RecursionError):
        pass
    return None


def nano_write_hints(rel: str, source: str) -> list[dict[str, Any]]:
    """Only full-file hook payloads can establish module-local reference counts."""
    if not rel.lower().endswith(".py") or len(source) > 96_000 or nano_mode() == "off":
        return []
    try:
        return nano_diagnostics(_parse_python(source, rel), rel)[:3]
    except (SyntaxError, ValueError, RecursionError):
        return []  # the syntax gate owns parse failures


def check_python_contracts(
    repo: str | Path,
    staged_files: dict[str, str],
    *,
    max_diagnostics: int = 12,
) -> dict[str, Any]:
    """Check the exact staged overlay, with a cumulative inline parse limit."""
    files = {str(k): v for k, v in staged_files.items() if str(k).lower().endswith(".py")}
    try:
        return _check_contracts(repo, files, max_diagnostics, isolated=False)
    except _NeedsWorker:
        pass  # Release the traceback and any partial ASTs before launching.
    return _isolated(dict(kind="contracts", repo=str(Path(repo).resolve()),
                          files=files, limit=max_diagnostics))


def _check_contracts(repo, staged_files, max_diagnostics, *, isolated):
    t0 = time.perf_counter()
    repo_p = Path(repo).resolve()
    staged_by_abs: dict[Path, str] = {}
    for rel, content in staged_files.items():
        if str(rel).lower().endswith(".py"):
            staged_by_abs[(repo_p / rel).resolve()] = content

    ast_cache = _ParseBudget(isolated)
    contracts: dict[tuple[Path, str], dict[str, Any] | None] = {}
    diagnostics: list[dict[str, Any]] = []
    nano: list[dict[str, Any]] = []
    review_mode = nano_mode()

    for rel, content in staged_files.items():
        if not str(rel).lower().endswith(".py"):
            continue
        abs_p = (repo_p / rel).resolve()
        ast_cache.clear()
        tree = _parse_module_source(abs_p, staged_by_abs, ast_cache)
        if tree is None:
            continue

        if review_mode != "off" and (review_mode == "strict" or len(nano) < 8):
            findings = nano_diagnostics(tree, rel)
            if findings and review_mode == "strict":
                # A large or unreadable baseline cannot establish that the
                # construct is new. Keep its findings advisory in that case.
                previous = _previous_nano_symbols(repo_p, abs_p, rel)
                if previous is not None:
                    for item in findings:
                        if (item["code"], item["symbol"]) not in previous:
                            item["severity"] = "error"
            nano.extend(findings)
            if review_mode == "strict":
                nano.sort(key=lambda d: d["severity"] != "error")
            del nano[8:]

        # 1) Collect imports in this file
        imported_submodules: dict[str, set[str]] = {}
        imported_top_plain: set[str] = set()
        imported_symbols: dict[str, tuple[Path, str]] = {}  # local_alias -> (target_file, target_sym)

        # Keep breadth-first diagnostic ordering without traversing the AST
        # three times. Only retain references to potential module attributes.
        scopes: list[ast.AST] = [tree]
        split_attributes = []
        module_paths = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                scopes.append(node)
            elif (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                  and node.value.id in _SPLIT_STDLIB_SUBMODULES):
                split_attributes.append(node)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    parts = alias.name.split(".")
                    if len(parts) >= 2:
                        imported_submodules.setdefault(parts[0], set()).add(parts[1])
                    else:
                        imported_top_plain.add(parts[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module and node.level == 0:
                    parts = node.module.split(".")
                    if len(parts) >= 2:
                        imported_submodules.setdefault(parts[0], set()).add(parts[1])
                    else:
                        for alias in node.names:
                            imported_submodules.setdefault(parts[0], set()).add(alias.name)
                key = (node.module, int(node.level or 0))
                if key not in module_paths:
                    module_paths[key] = _resolve_module_file(repo_p, rel, *key)
                mod_fp = module_paths[key]
                if mod_fp is not None:
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        local_nm = alias.asname or alias.name
                        imported_symbols[local_nm] = (mod_fp, alias.name)

        # Also index local classes/functions defined in the same file
        local_contracts: dict[str, dict[str, Any]] = {}
        local_names = {node.name for node in tree.body
                       if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))}

        def _get_contract(sym_name: str) -> dict[str, Any] | None:
            if sym_name in local_contracts:
                return local_contracts[sym_name]
            if sym_name in local_names:
                c = _extract_callable_contract(tree, sym_name)
                if c is not None:
                    local_contracts[sym_name] = c
                return c
            ref = imported_symbols.get(sym_name)
            if ref is None:
                return None
            mod_fp, orig_nm = ref
            key = (mod_fp, orig_nm)
            if key in contracts:
                return contracts[key]
            # Retain compact contracts across lookups, not the entire AST of
            # every imported file. Resolve siblings from the same parse.
            ast_cache.clear()
            mod_tree = _parse_module_source(mod_fp, staged_by_abs, ast_cache)
            if mod_tree is None:
                return None
            for sibling, name in imported_symbols.values():
                if sibling == mod_fp and (sibling, name) not in contracts:
                    found = _extract_callable_contract(mod_tree, name)
                    if found is not None or mod_fp.name != "__init__.py":
                        contracts[sibling, name] = found
            c = contracts.get(key)
            # Handle re-exports via package __init__.py if needed (1 hop)
            if c is None and mod_fp.name == "__init__.py":
                for st in mod_tree.body:
                    if isinstance(st, ast.ImportFrom):
                        for al in st.names:
                            if (al.asname or al.name) == orig_nm:
                                sub_fp = _resolve_module_file(
                                    repo_p,
                                    mod_fp.relative_to(repo_p).as_posix(),
                                    st.module,
                                    int(st.level or 0),
                                )
                                if sub_fp is not None:
                                    sub_tree = _parse_module_source(sub_fp, staged_by_abs, ast_cache)
                                    if sub_tree is not None:
                                        c = _extract_callable_contract(sub_tree, al.name)
                                        break
            contracts[key] = c
            ast_cache.clear()
            if c is not None:
                local_contracts[sym_name] = c
            return c

        # 2) Check MISSING_SUBMODULE_IMPORT (e.g. `urllib.parse.quote` when only `import urllib.request`)
        for node in split_attributes:
            pkg = node.value.id
            sub = node.attr
            if sub in _SPLIT_STDLIB_SUBMODULES[pkg]:
                seen_subs = imported_submodules.get(pkg, set())
                if sub not in seen_subs and (seen_subs or pkg in imported_top_plain):
                    diagnostics.append({
                        "file": rel,
                        "line": int(getattr(node, "lineno", 0) or 0),
                        "severity": "error",
                        "code": "MISSING_SUBMODULE_IMPORT",
                        "message": f"`{pkg}.{sub}` is used without `import {pkg}.{sub}` (imported: {sorted(seen_subs) or [pkg]}).",
                        "fix_hint": f"Add `import {pkg}.{sub}`",
                    })

        # 3) Walk each scope (module + functions/methods) for INVALID_KWARG, MISSING_METHOD, SUSPECT_DICT_KEY
        for scope in scopes:
            # Map var_name -> class_name (for direct construction `v = Cls(...)` or `v = Cls(...).start()`)
            var_types: dict[str, str] = {}
            # Map var_name -> (callee_name, static_return_keys)
            var_dict_keys: dict[str, tuple[str, set[str]]] = {}
            body_stmts = getattr(scope, "body", [])

            def _scan_stmts(stmts, var_types, var_dict_keys) -> None:
                for st in stmts:
                    # Simple assignments: `x = Class(...)`, `x = Class(...).start()`, `x = fn(...)`
                    if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
                        vname = st.targets[0].id
                        val = st.value
                        prior_type = var_types.pop(vname, None)
                        var_dict_keys.pop(vname, None)
                        if isinstance(val, ast.Call):
                            if isinstance(val.func, ast.Name):
                                c = _get_contract(val.func.id)
                                if c is not None:
                                    if c["kind"] == "class":
                                        var_types[vname] = val.func.id
                                    elif c.get("return_keys"):
                                        var_dict_keys[vname] = (val.func.id, c["return_keys"])
                            elif isinstance(val.func, ast.Attribute) and isinstance(val.func.value, ast.Call) and isinstance(val.func.value.func, ast.Name):
                                cls_nm = val.func.value.func.id
                                c = _get_contract(cls_nm)
                                if c is not None and c["kind"] == "class":
                                    mc = (c.get("method_contracts") or {}).get(val.func.attr)
                                    if mc and mc.get("returns_self"):
                                        var_types[vname] = cls_nm
                            elif isinstance(val.func, ast.Attribute) and isinstance(val.func.value, ast.Name):
                                owner_cls = (prior_type if val.func.value.id == vname
                                             else var_types.get(val.func.value.id))
                                if owner_cls:
                                    oc = _get_contract(owner_cls)
                                    if oc and oc["kind"] == "class":
                                        mc = (oc.get("method_contracts") or {}).get(val.func.attr)
                                        if mc and mc.get("return_keys"):
                                            var_dict_keys[vname] = (f"{owner_cls}.{val.func.attr}", mc["return_keys"])
                                        elif mc and mc.get("returns_self"):
                                            var_types[vname] = owner_cls
                    # `for item in fn_returning_list_of_dicts:`
                    if isinstance(st, ast.For) and isinstance(st.target, ast.Name):
                        if isinstance(st.iter, ast.Name) and st.iter.id in var_dict_keys:
                            var_dict_keys[st.target.id] = var_dict_keys[st.iter.id]
                    for sub in _expression_nodes(st):
                        if isinstance(sub, ast.Call):
                            # Check INVALID_KWARG on direct function/class calls
                            if isinstance(sub.func, ast.Name) and sub.keywords:
                                c = _get_contract(sub.func.id)
                                if c is not None and not c.get("has_kwargs", True) and c.get("params"):
                                    for kw in sub.keywords:
                                        if kw.arg is None:
                                            continue
                                        if kw.arg not in c["params"]:
                                            sugg = _suggest_name(kw.arg, c["params"])
                                            diagnostics.append({
                                                "file": rel,
                                                "line": int(getattr(sub, "lineno", 0) or 0),
                                                "severity": "error",
                                                "code": "INVALID_KWARG",
                                                "symbol": sub.func.id,
                                                "message": f"`{sub.func.id}()` has no parameter `{kw.arg}`.",
                                                "fix_hint": f"Valid candidates: {', '.join(sugg)}" if sugg else f"Params: {', '.join(sorted(c['params'])[:8])}",
                                            })
                            # Check MISSING_METHOD and method INVALID_KWARG on known typed receiver
                            elif isinstance(sub.func, ast.Attribute) and isinstance(sub.func.value, ast.Name):
                                recv = sub.func.value.id
                                meth = sub.func.attr
                                cls_nm = var_types.get(recv)
                                if cls_nm:
                                    c = _get_contract(cls_nm)
                                    if c is not None and c["kind"] == "class" and not c.get("has_dynamic_attr", True):
                                        if meth not in (c.get("methods") or set()):
                                            sugg = _suggest_name(meth, c.get("methods") or set())
                                            diagnostics.append({
                                                "file": rel,
                                                "line": int(getattr(sub, "lineno", 0) or 0),
                                                "severity": "error",
                                                "code": "MISSING_METHOD",
                                                "symbol": f"{cls_nm}.{meth}",
                                                "message": f"`{cls_nm}` has no method/attribute `{meth}`.",
                                                "fix_hint": f"Did you mean `{sugg[0]}`?" if sugg else "",
                                            })
                                        else:
                                            mc = (c.get("method_contracts") or {}).get(meth)
                                            if mc and not mc.get("has_kwargs", True) and sub.keywords:
                                                for kw in sub.keywords:
                                                    if kw.arg is not None and kw.arg not in mc["params"]:
                                                        sugg = _suggest_name(kw.arg, mc["params"])
                                                        diagnostics.append({
                                                            "file": rel,
                                                            "line": int(getattr(sub, "lineno", 0) or 0),
                                                            "severity": "error",
                                                            "code": "INVALID_KWARG",
                                                            "symbol": f"{cls_nm}.{meth}",
                                                            "message": f"`{cls_nm}.{meth}()` has no parameter `{kw.arg}`.",
                                                            "fix_hint": f"Did you mean `{sugg[0]}`?" if sugg else "",
                                                        })
                                # Check SUSPECT_DICT_KEY on `item.get("bad_key")` (when not in `or` fallback chain)
                                if meth == "get" and recv in var_dict_keys and sub.args:
                                    a0 = sub.args[0]
                                    if isinstance(a0, ast.Constant) and isinstance(a0.value, str):
                                        src_fn, valid_keys = var_dict_keys[recv]
                                        if a0.value not in valid_keys:
                                            sugg = _suggest_name(a0.value, valid_keys)
                                            diagnostics.append({
                                                "file": rel,
                                                "line": int(getattr(sub, "lineno", 0) or 0),
                                                "severity": "warning",
                                                "code": "SUSPECT_DICT_KEY",
                                                "symbol": src_fn,
                                                "message": f"Key `{a0.value!r}` not in static return keys {sorted(valid_keys)} of `{src_fn}`.",
                                                "fix_hint": f"Did you mean `{sugg[0]!r}`?" if sugg else "",
                                            })
                    if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        continue
                    # An assignment on one conditional path must never be
                    # treated as an established type on a sibling path.
                    blocks = [getattr(st, attr, None) for attr in ("body", "orelse", "finalbody")]
                    blocks.extend(h.body for h in getattr(st, "handlers", []))
                    blocks.extend(c.body for c in getattr(st, "cases", []))
                    branches = []
                    for block in blocks:
                        if isinstance(block, list) and block:
                            branch = (var_types.copy(), var_dict_keys.copy())
                            _scan_stmts(block, *branch)
                            branches.append(branch)
                    for types, keys in branches:
                        for key in tuple(var_types):
                            if types.get(key) != var_types[key]:
                                var_types.pop(key)
                        for key in tuple(var_dict_keys):
                            if keys.get(key) != var_dict_keys[key]:
                                var_dict_keys.pop(key)

            _scan_stmts(body_stmts, var_types, var_dict_keys)

    # Keep correctness findings ahead of size advice under a diagnostic cap.
    diagnostics.extend(nano)
    if review_mode == "strict":
        diagnostics.sort(key=lambda d: d["severity"] != "error")
    # Deduplicate diagnostics by (file, line, code, message)
    deduped: list[dict[str, Any]] = []
    seen_sig: set[tuple[str, int, str, str]] = set()
    for d in diagnostics:
        sig = (d["file"], d["line"], d["code"], d["message"])
        if sig not in seen_sig:
            seen_sig.add(sig)
            deduped.append(d)
            if len(deduped) >= max_diagnostics:
                break

    errors = [d for d in deduped if d["severity"] == "error"]
    warnings = [d for d in deduped if d["severity"] != "error"]
    return {
        "ok": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "diagnostics": deduped,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _worker_main() -> None:
    start = time.perf_counter()
    req = json.load(sys.stdin.buffer)
    result = _check_contracts(req["repo"], req["files"], req["limit"], isolated=True)
    from time import process_time
    sys.path.append(str(Path(__file__).resolve().parents[1] / "platform"))
    from process_memory import memory_sample

    rss, peak, private = memory_sample()
    result["worker"] = {
        "rss_mib": rss,
        "peak_rss_mib": peak,
        "private_mib": private,
        "cpu_ms": round(process_time() * 1000, 2),
        "work_ms": round((time.perf_counter() - start) * 1000, 2),
    }
    sys.stdout.buffer.write(json.dumps(result).encode("utf-8"))


if __name__ == "__main__":
    _worker_main()
