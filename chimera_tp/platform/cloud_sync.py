"""Check the location of a Mirage I/O endpoint without triggering Windows CldApi.dll handle leaks.

Note: On Windows 11, calling ``CldApi.dll!CfGetSyncRootInfoByPath`` repeatedly leaks one
``PROCESS_QUERY_INFORMATION | PROCESS_VM_READ`` (``0x1410``) self-process handle per call
inside ``CldApi.dll``. Instead, we read the OS ``SyncRootManager`` registry table (the
exact table ``CfGetSyncRootInfoByPath`` consults) plus zero-handle ``GetFileAttributesW``
cloud placeholder bits (PINNED / UNPINNED / RECALL_ON_DATA_ACCESS).
"""

from __future__ import annotations

import ctypes
from functools import lru_cache
import os
from pathlib import Path
import time

_NOT_IN_SYNC_ROOT = 0x80070186
_MISSING = {0x80070002, 0x80070003}
_CLOUD_PLACEHOLDER_MASK = 0x00080000 | 0x00100000 | 0x00400000  # PINNED | UNPINNED | RECALL_ON_DATA_ACCESS
_SYNC_ROOT_CACHE_TTL_S = 30.0
_sync_roots_cache: tuple[float, tuple[str, ...]] = (0.0, ())


@lru_cache(maxsize=1)
def _k32_get_file_attributes():
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    fn = k32.GetFileAttributesW
    fn.argtypes = (wintypes.LPCWSTR,)
    fn.restype = wintypes.DWORD
    return fn


def _norm_win_path(raw: str) -> str:
    return os.path.normcase(os.path.normpath(str(raw).strip())).rstrip("\\/")


def _discover_windows_sync_roots() -> tuple[str, ...]:
    """Read registered Windows Cloud Filter sync roots from Registry + env (zero handle leaks)."""
    now = time.monotonic()
    cached_at, cached_roots = _sync_roots_cache
    if cached_at > 0.0 and (now - cached_at) < _SYNC_ROOT_CACHE_TTL_S:
        return cached_roots

    roots: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        norm = _norm_win_path(val)
        if norm and norm not in seen:
            seen.add(norm)
            roots.append(norm)

    for env_k in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer"):
        v = os.environ.get(env_k, "").strip()
        if v:
            _add(v)

    try:
        import winreg  # type: ignore

        for hive, sub in (
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\SyncRootManager"),
            (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\SyncRootManager"),
        ):
            try:
                with winreg.OpenKey(hive, sub) as key:
                    n_sub = winreg.QueryInfoKey(key)[0]
                    for i in range(n_sub):
                        skn = winreg.EnumKey(key, i)
                        try:
                            with winreg.OpenKey(key, skn + r"\UserSyncRoots") as usr:
                                n_val = winreg.QueryInfoKey(usr)[1]
                                for j in range(n_val):
                                    _, vv, _ = winreg.EnumValue(usr, j)
                                    if isinstance(vv, str) and vv.strip():
                                        _add(vv)
                        except OSError:
                            pass
            except OSError:
                pass

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\OneDrive\Accounts") as accs:
                n_acc = winreg.QueryInfoKey(accs)[0]
                for i in range(n_acc):
                    skn = winreg.EnumKey(accs, i)
                    try:
                        with winreg.OpenKey(accs, skn) as ak:
                            uf, _ = winreg.QueryValueEx(ak, "UserFolder")
                            if isinstance(uf, str) and uf.strip():
                                _add(uf)
                    except OSError:
                        pass
        except OSError:
            pass
    except Exception:
        pass

    result = tuple(roots)
    globals()["_sync_roots_cache"] = (now, result)
    return result


def _root_hresult(path: Path) -> int:
    if os.name != "nt":
        raise OSError("Windows Cloud Files API unavailable on non-NT platform")

    raw_str = str(path)
    attrs = int(_k32_get_file_attributes()(raw_str))
    if attrs == 0xFFFFFFFF:
        return 0x80070003  # ERROR_PATH_NOT_FOUND
    if attrs & _CLOUD_PLACEHOLDER_MASK:
        return 0

    norm_p = _norm_win_path(raw_str)
    for root in _discover_windows_sync_roots():
        if norm_p == root or norm_p.startswith(root + "\\"):
            return 0
    return _NOT_IN_SYNC_ROOT


def endpoint_scope(path: Path) -> str:
    """Check both sides of a junction and the parents of a not-yet-created endpoint."""
    try:
        absolute = path.absolute()
        real = absolute.resolve()
        candidates = dict.fromkeys((absolute, *absolute.parents, real, *real.parents))
        found_local = False
        uncertain = False
        for directory in candidates:
            result = _root_hresult(directory)
            if result == 0:
                return "cloud"
            if result == _NOT_IN_SYNC_ROOT:
                found_local = True
            elif result not in _MISSING:
                uncertain = True
        return "local" if found_local and not uncertain else "unknown"
    except (AttributeError, OSError, RuntimeError, ValueError):
        return "unknown"
