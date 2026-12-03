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
HAS_NATIVE = bool(NATIVE_SUFFIX and any((ROOT / (name + NATIVE_SUFFIX)).is_file() for name in NATIVE_FILES))


class DistributionWithCtLibrary(Distribution):
    def has_ext_modules(self):
        # A ctypes sidecar requires platlib, but has no dependency on the CPython ABI.
        return HAS_NATIVE or super().has_ext_modules()


class HostPackageData(build_py):
    def find_data_files(self, package, src_dir):
        return [
            filename
            for filename in super().find_data_files(package, src_dir)
            if Path(filename).suffix not in {".dll", ".so"} or Path(filename).suffix == NATIVE_SUFFIX
        ]


class PlatformWheel(bdist_wheel):
    def get_tag(self):
        python_tag, abi, platform_tag = super().get_tag()
        if HAS_NATIVE:
            return "py3", "none", platform_tag
        return python_tag, abi, platform_tag


setup(distclass=DistributionWithCtLibrary, cmdclass={"build_py": HostPackageData, "bdist_wheel": PlatformWheel})
