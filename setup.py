"""Select the optional native payload for the host wheel. Runtime imports use the stdlib."""

import platform
import sys
from pathlib import Path

from setuptools import Distribution, setup
from setuptools.command.build_py import build_py

try:
    from setuptools.command.bdist_wheel import bdist_wheel
except ImportError:  # setuptools 68–70 and the standalone wheel build command
    from wheel.bdist_wheel import bdist_wheel


ROOT = Path(__file__).parent
MACHINE = platform.machine().lower()
NATIVE_SUFFIX = None
if MACHINE in {"amd64", "x86_64"}:
    if sys.platform == "win32":
        NATIVE_SUFFIX = ".dll"
    elif sys.platform.startswith("linux"):
        NATIVE_SUFFIX = ".so"

NATIVE_FILES = ("chimera_tp/_chimera_core", "chimera_tp/platform/frontier/_axiom_numeric")
if NATIVE_SUFFIX == ".so":
    NATIVE_FILES += ("chimera_tp/platform/_chimera_pipewire", "chimera_tp/platform/_chimera_x264")
RTC = "chimera-rtc.exe" if NATIVE_SUFFIX == ".dll" else "chimera-rtc"
HAS_NATIVE = bool(NATIVE_SUFFIX and (
    any((ROOT / (name + NATIVE_SUFFIX)).is_file() for name in NATIVE_FILES)
    or (ROOT / "chimera_tp" / "_bin" / RTC).is_file()
    or (NATIVE_SUFFIX == ".dll" and (ROOT / "chimera_tp/_bin/chimera_nvenc.dll").is_file())
))


class DistributionWithCtLibrary(Distribution):
    def has_ext_modules(self):
        # A ctypes sidecar requires platlib, but has no dependency on the CPython ABI.
        return HAS_NATIVE or super().has_ext_modules()


class HostPackageData(build_py):
    @staticmethod
    def host_file(filename):
        path = Path(filename)
        if path.name in {"chimera-rtc", "chimera-rtc.exe"}:
            return bool(NATIVE_SUFFIX and path.name == RTC)
        return path.suffix not in {".dll", ".so"} or path.suffix == NATIVE_SUFFIX

    def find_data_files(self, package, src_dir):
        return [filename for filename in super().find_data_files(package, src_dir)
                if self.host_file(filename)]


class PlatformWheel(bdist_wheel):
    def get_tag(self):
        python_tag, abi, platform_tag = super().get_tag()
        if HAS_NATIVE:
            return "py3", "none", platform_tag
        return python_tag, abi, platform_tag


setup(distclass=DistributionWithCtLibrary, cmdclass={"build_py": HostPackageData, "bdist_wheel": PlatformWheel})
