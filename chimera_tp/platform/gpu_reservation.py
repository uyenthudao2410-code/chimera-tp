"""Cooperative GPU priority for a workstation job in the current Windows session.

The named event exists while any participating workload holds an owner handle.
Windows closes handles when a process exits, including after abnormal termination.
There is no polling service, lock file, process enumeration, or cross-machine state.
"""

import os
from contextlib import contextmanager
from functools import lru_cache

_EVENT_NAME = r"Local\ChimeraTP.WorkstationGpuReservation.v1"
_GLOBAL_EVENT_NAME = r"Global\ChimeraTP.WorkstationGpuReservation.v1"
_SYNCHRONIZE = 0x00100000
_ERROR_FILE_NOT_FOUND = 2


@lru_cache(maxsize=1)
def _api():
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateEventW.restype = wintypes.HANDLE
    kernel.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.OpenEventW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.GetCurrentProcessId.argtypes = []
    kernel.GetCurrentProcessId.restype = wintypes.DWORD
    kernel.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    kernel.ProcessIdToSessionId.restype = wintypes.BOOL
    return kernel


def _event_present(name: str) -> bool:
    if os.name != "nt":
        return False
    import ctypes

    api = _api()
    handle = api.OpenEventW(_SYNCHRONIZE, False, name)
    if not handle:
        return ctypes.get_last_error() != _ERROR_FILE_NOT_FOUND
    api.CloseHandle(handle)
    return True


def _current_session_id() -> int | None:
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    api = _api()
    session_id = wintypes.DWORD(0)
    if api.ProcessIdToSessionId(api.GetCurrentProcessId(), ctypes.byref(session_id)):
        return int(session_id.value)
    return None


@contextmanager
def reserve_workstation_gpu():
    """Hold workstation priority for this scope. A caller can report failed acquisition."""
    handle = _api().CreateEventW(None, True, True, _EVENT_NAME) if os.name == "nt" else None
    try:
        yield bool(handle)
    finally:
        if handle:
            _api().CloseHandle(handle)


def workstation_gpu_reserved():
    """Cheap, zero-spawn presence check across Local and Global session namespaces."""
    if os.name != "nt":
        return False
    return _event_present(_EVENT_NAME) or _event_present(_GLOBAL_EVENT_NAME)


def reservation_diagnostics() -> dict[str, object]:
    """Return structured Local/Global reservation visibility and current Windows session ID."""
    if os.name != "nt":
        return {
            "supported": False,
            "reserved": False,
            "local_reserved": False,
            "global_reserved": False,
            "session_id": None,
        }
    local_reserved = _event_present(_EVENT_NAME)
    global_reserved = _event_present(_GLOBAL_EVENT_NAME)
    return {
        "supported": True,
        "reserved": bool(local_reserved or global_reserved),
        "local_reserved": local_reserved,
        "global_reserved": global_reserved,
        "session_id": _current_session_id(),
    }
