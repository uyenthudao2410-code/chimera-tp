"""Linux resident samples share the console's operating-system counters."""

from pathlib import Path

from chimera_genesis import inventory, sample, times

__all__ = ["inventory", "sample", "temperature", "times"]

_CPU_ZONE_TYPES = (
    "x86_pkg_temp",
    "coretemp",
    "k10temp",
    "zenpower",
    "cpu-thermal",
    "cpu_thermal",
    "soc_thermal",
    "soc-thermal",
    "pkg_temp",
    "tcpu",
)


def temperature(
    thermal_root: str | Path = "/sys/class/thermal",
    hwmon_root: str | Path = "/sys/class/hwmon",
):
    cpu_values = []
    fallback_values = []
    t_root = Path(thermal_root)
    if t_root.is_dir():
        for zone in t_root.glob("thermal_zone*"):
            try:
                value = float((zone / "temp").read_text(encoding="ascii").strip()) / 1000.0
            except (OSError, ValueError):
                continue
            if not (0.0 < value < 125.0):
                continue
            try:
                ztype = (zone / "type").read_text(encoding="ascii", errors="ignore").strip().lower()
            except OSError:
                ztype = ""
            if any(tok in ztype for tok in _CPU_ZONE_TYPES):
                cpu_values.append(value)
            elif ztype.startswith("acpitz") and value >= 105.0:
                # Ignore static BIOS/ACPI placeholder constants (e.g. 114.0C on desktop boards)
                continue
            else:
                fallback_values.append(value)
    if cpu_values:
        return round(max(cpu_values), 1)

    h_root = Path(hwmon_root)
    if h_root.is_dir():
        for hw in h_root.glob("hwmon*"):
            try:
                hname = (hw / "name").read_text(encoding="ascii", errors="ignore").strip().lower()
            except OSError:
                hname = ""
            if any(tok in hname for tok in _CPU_ZONE_TYPES):
                for tin in hw.glob("temp*_input"):
                    try:
                        val = float(tin.read_text(encoding="ascii").strip()) / 1000.0
                        if 0.0 < val < 125.0:
                            cpu_values.append(val)
                    except (OSError, ValueError):
                        continue
        if cpu_values:
            return round(max(cpu_values), 1)

    return round(max(fallback_values), 1) if fallback_values else None

