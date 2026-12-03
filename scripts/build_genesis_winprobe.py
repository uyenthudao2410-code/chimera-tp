"""Generate the portable CFFI declarations for the kernel's Windows telemetry API."""

from pathlib import Path

from cffi import FFI


def main():
    builder = FFI()
    builder.cdef("""
        typedef unsigned int DWORD;
        typedef unsigned long long ULONGLONG;
        typedef struct {
            DWORD dwLowDateTime, dwHighDateTime;
        } FILETIME;
        typedef struct {
            DWORD cbSize, dwTime;
        } LASTINPUTINFO;
        typedef struct {
            unsigned char ACLineStatus, BatteryFlag, BatteryLifePercent, SystemStatusFlag;
            DWORD BatteryLifeTime, BatteryFullLifeTime;
        } SYSTEM_POWER_STATUS;
        typedef struct {
            DWORD dwLength, dwMemoryLoad;
            ULONGLONG ullTotalPhys, ullAvailPhys, ullTotalPageFile, ullAvailPageFile,
                      ullTotalVirtual, ullAvailVirtual, ullAvailExtendedVirtual;
        } MEMORYSTATUSEX;

        int __stdcall GetSystemTimes(FILETIME *, FILETIME *, FILETIME *);
        ULONGLONG __stdcall GetTickCount64(void);
        int __stdcall GetLastInputInfo(LASTINPUTINFO *);
        int __stdcall GetSystemPowerStatus(SYSTEM_POWER_STATUS *);
        int __stdcall GlobalMemoryStatusEx(MEMORYSTATUSEX *);
    """)
    module = "chimera_tp.platform.genesis._win32_abi"
    builder.set_source(module, None)
    root = Path(__file__).resolve().parents[1]
    builder.emit_python_code(str(root.joinpath(*module.split(".")).with_suffix(".py")))


if __name__ == "__main__":
    main()
