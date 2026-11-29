"""Check the location of a Mirage I/O endpoint using the Windows Cloud Files API."""

from __future__ import annotations

import ctypes
from functools import lru_cache
from pathlib import Path

_NOT_IN_SYNC_ROOT = 0x80070186
_MISSING = {0x80070002, 0x80070003}


@lru_cache(maxsize=1)
def _cloud_query():
    from ctypes import wintypes

    query = ctypes.WinDLL("CldApi").CfGetSyncRootInfoByPath
    query.argtypes = (
        wintypes.LPCWSTR, ctypes.c_int, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
    )
    query.restype = ctypes.c_long
    return query


def _root_hresult(path: Path) -> int:
    from ctypes import wintypes

    # CF_SYNC_ROOT_BASIC_INFO contains one LARGE_INTEGER (SyncRootFileId).
    root_id = ctypes.c_int64()
    written = wintypes.DWORD()
    return _cloud_query()(str(path), 0, ctypes.byref(root_id), ctypes.sizeof(root_id),
                          ctypes.byref(written)) & 0xFFFFFFFF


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
