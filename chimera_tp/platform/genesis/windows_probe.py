"""Read Windows kernel counters without keeping a second FFI runtime in the daemon."""

from __future__ import annotations

from ._win32_abi import ffi

# Windows KnownDLLs. Only the pre-generated signatures are loaded in the resident process.
kernel = ffi.dlopen("kernel32.dll")
user = ffi.dlopen("user32.dll")


def times():
    counters = ffi.new("FILETIME[3]")
    if not kernel.GetSystemTimes(counters, counters + 1, counters + 2):
        return None
    idle, system, user_time = (
        (counter.dwHighDateTime << 32) | counter.dwLowDateTime for counter in counters
    )
    return idle, system + user_time


def sample(previous, power):
    up_ms = kernel.GetTickCount64()
    last = ffi.new("LASTINPUTINFO *", {"cbSize": ffi.sizeof("LASTINPUTINFO")})
    idle_s = ((up_ms - last.dwTime) & 0xffffffff) / 1000 if user.GetLastInputInfo(last) else None
    battery = ffi.new("SYSTEM_POWER_STATUS *")
    if kernel.GetSystemPowerStatus(battery) and battery.BatteryFlag not in (128, 255):
        if battery.ACLineStatus == 0:
            power = "battery"
        elif battery.ACLineStatus == 1 and power == "unknown":
            power = "daytime"

    current = times()
    cpu = None
    if previous and current and current[1] > previous[1]:
        busy = 1 - (current[0] - previous[0]) / (current[1] - previous[1])
        cpu = round(max(0, min(100, 100 * busy)), 1)
    mem = ffi.new("MEMORYSTATUSEX *", {"dwLength": ffi.sizeof("MEMORYSTATUSEX")})
    measured = kernel.GlobalMemoryStatusEx(mem) and mem.ullTotalPhys > 0
    return {
        "power": power,
        "uptime_s": up_ms // 1000,
        "idle_s": idle_s,
        "cpu_pct": cpu,
        "free_ram_gb": round(mem.ullAvailPhys / 2**30, 2) if measured else 0.0,
        "ram_pct": round(100 * (1 - mem.ullAvailPhys / mem.ullTotalPhys), 1) if measured else None,
    }, current
